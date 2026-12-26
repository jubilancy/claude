#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
story_to_csv.py - Turn a SuperStock story (a themed picture set) into a CSV, one row per picture.

What it does:
- Makes no web requests. It joins two JSON files saved beforehand:
    --story      {"name", "description", "url", "assets": [{sku, caption, urlSlug, ...}]}
                 The pictures of the story, in story order. "shadowCaption", when present, goes in
                 site_title only: it is SuperStock's own headline and can disagree with the caption.
    --connector  {"query_assets": {sku: record}, "search_assets": {sku: record}, "get_asset": {sku: record}}
                 Records returned by the SuperStock connector tools of the same names.
- Prefers get_asset (up to 25 keywords), then search_assets (first 12 keywords), then query_assets.
- Cleans captions (HTML entities, doubled quotes, repeated spaces) and copies the dates named in them.
- Writes the CSV as UTF-8 with BOM, so accents open correctly in spreadsheet programs.
- Rewrites the output on every run. Repeated SKUs are skipped on purpose.
- Writes results-log-{timestamp}.txt in the current folder every run.

Preview images are watermarked. Final use of a picture needs a licence from SuperStock.

Usage:
    uv run scripts/superstock/story_to_csv.py --story story.json --connector connector.json --output story.csv
"""

import argparse
import csv
import html
import json
import re
import sys
from datetime import datetime
from pathlib import Path

COLS = ["position", "sku", "title", "site_title", "caption", "dates_in_caption", "tags", "collection", "credit", "author",
        "supplier", "license", "editorial_only", "width", "height", "orientation", "image_url", "thumbnail_url",
        "link", "country_limits", "story_title", "story_description", "story_url"]

ORD = (r"(?:\d{1,2}(?:st|nd|rd|th)|(?:fif|six|seven|eigh|nin|ten|elev|twelf|thirteen|fourteen|fifteen|sixteen"
       r"|seventeen|eighteen|nineteen)th|eleventh)")
SEP = r"(?:\s*(?:to|and|or|,|-|–)\s*|\s+)(?:(?:the\s)?(?:beginning|end) of the\s)?"
DATES = re.compile(
    rf"\b{ORD}(?:{SEP}{ORD})?[\s-]*centur(?:y|ies)\b"
    r"|\b\d{1,4}(?:\s?-\s?\d{1,4})?\s(?:B\.C\.(?:\sto\sA\.D\.\s\d+)?|CE\b|BCE\b)"
    r"|\b(?:c\.?\s?|circa\s|ca\.\s)?(?:[5-9]\d\d\s?~\s?)?1[0-9]{3}"
    r"(?:'?s\b|(?:\s?[-–~/]\s?(?:c\.\s?)?(?!00\b)\d{2,4})?\b)", re.I)


def clean(s):
    s = html.unescape(html.unescape(s or "")).replace('""', '"')
    return re.sub(r"\s+", " ", s).strip()


def short_title(caption, limit=100):
    """First sentence of the caption (plus the next when very short), cut at a word when long."""
    text = re.sub(r"\s*Date:.*$", "", caption)
    parts = re.split(r"(?<!approx)(?<!Handcol)(?<=[a-z\d)\"'’,]{2})\.+\s*(?=[A-Z\"'])", text)
    t = parts[0].strip()
    for extra in parts[1:]:
        if len(t) >= 25:
            break
        t += ". " + extra.strip()
    t = t.rstrip(". ,")
    if len(t) <= limit:
        return t
    return t[:limit].rsplit(" ", 1)[0].rstrip(",;:&/ ") + "…"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--story", required=True)
    ap.add_argument("--connector", required=True)
    ap.add_argument("--output", default="superstock-story.csv")
    a = ap.parse_args()
    start = datetime.now()
    ok, skipped, errors, warnings, rows = [], [], [], [], []
    story = json.loads(Path(a.story).read_text(encoding="utf-8"))
    con = json.loads(Path(a.connector).read_text(encoding="utf-8"))
    seen = set()
    for pos, s in enumerate(story["assets"], 1):
        sku = s.get("sku", f"(no sku, position {pos})")
        if sku in seen:
            skipped.append((sku, "repeated SKU"))
            continue
        seen.add(sku)
        try:
            q = con["query_assets"].get(sku, {})
            f = con["search_assets"].get(sku, {}).get("asset", {})
            g = con["get_asset"].get(sku, {})
            if not (q or f or g):
                errors.append((sku, "no connector record"))
                continue

            def pick(*vals):
                return next((v for v in vals if v not in (None, "", [])), "")

            caption = clean(pick(g.get("caption"), q.get("caption"), s.get("caption")))
            dates = list(dict.fromkeys(re.sub(r"\s+", " ", m.group(0)) for m in DATES.finditer(caption)))
            tags = pick(g.get("keywords"), f.get("keywords")) or []
            w = int(pick(g.get("width"), q.get("width"), s.get("width")))
            h = int(pick(g.get("height"), q.get("height"), s.get("height")))
            ed = pick(g.get("editorial_use_only"), f.get("editorial_use_only"))
            limits = "" if g else "not checked"
            if g.get("restricted_countries"):
                word = "only sold in" if g.get("is_geo_restriction_inclusive") else "not sold in"
                limits = f"{word} {', '.join(g['restricted_countries'])}"
            rows.append(dict(zip(COLS, [
                pos, sku, short_title(caption), clean(s.get("shadowCaption")), caption, "; ".join(dates),
                "; ".join(clean(t) for t in tags), f.get("collection_name", ""),
                clean(pick(g.get("credit"), s.get("credit"))),
                clean(pick(g.get("author"), q.get("author"), f.get("photographer_name"), s.get("author"))),
                clean(pick(g.get("supplier_title"), f.get("supplier_name"), s.get("supplierTitle"))),
                pick(g.get("license_type"), q.get("license_type"), f.get("license_type")).replace("_", " "),
                {True: "yes", False: "no"}.get(ed, "not stated"), w, h,
                "square" if abs(w - h) / max(w, h) < 0.05 else "landscape" if w > h else "portrait",
                pick(g.get("preview_url"), q.get("preview_url")), pick(g.get("thumb_url"), q.get("thumb_url")),
                pick(g.get("asset_url"), q.get("asset_url")), limits,
                story["name"], story["description"], story["url"]])))
            ok.append((sku, rows[-1]["title"]))
            blank = [c for c in ("title", "caption", "tags", "image_url", "link", "license", "credit") if not rows[-1][c]]
            if blank:
                warnings.append((sku, "empty: " + ", ".join(blank)))
        except Exception as e:
            errors.append((sku, f"{type(e).__name__}: {e}"))

    with open(a.output, "w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, COLS)
        wr.writeheader()
        wr.writerows(rows)

    end = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")

    def block(t, r):
        return "\n".join([f"{t} ({len(r)})"] + ([f"  {x}\n    {d}" for x, d in r] or ["  (none)"]))

    log.write_text("\n".join([
        f"Run started : {start:%Y-%m-%d %H:%M:%S}", f"Run finished: {end:%Y-%m-%d %H:%M:%S} (duration {end - start})",
        f"Input       : {a.story}, {a.connector}", f"Output      : {a.output}", "", "SUMMARY",
        f"  total pictures     : {len(story['assets'])}", f"  done this run      : {len(ok)}",
        "  already done       : 0", f"  skipped on purpose : {len(skipped)}", f"  errors             : {len(errors)}", "",
        block("SUCCESSFUL: WRITTEN", ok), "", block("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", []), "",
        block("SKIPPED ON PURPOSE: repeated SKUs", skipped), "", block("ERRORS", errors), "",
        block("WARNINGS (empty cells)", warnings), ""]), encoding="utf-8")
    print(f"{len(ok)} written, {len(skipped)} skipped, {len(errors)} errors, {len(warnings)} warnings\n"
          f"CSV: {a.output}\nLog: {log.resolve()}")


if __name__ == "__main__":
    sys.exit(main())
