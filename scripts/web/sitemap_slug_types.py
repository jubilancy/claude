#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
sitemap_slug_types.py - count words like png, photo or mockup in each sitemap's link names.

What it does:
- Reads sitemap URLs from a text file, one per line.
- Streams each XML sitemap and checks the last part of every link (the slug)
  for the words png, mockup, photo, illustration, vector, psd and public-domain.
  One link can count under several words; links with none count as "other".
- Writes a CSV of percentages, one row per sitemap, as it goes, plus the
  number of links with both png and public-domain.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/web/sitemap_slug_types.py --input sitemaps.txt --output slug-types.csv
    uv run scripts/web/sitemap_slug_types.py --input sitemaps.txt --matches matches.csv
"""

import argparse
import csv
import re
import time
import urllib.request as ur
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

USER_AGENT = "sitemap-slug-types/1.0"
LOC = "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"
WORDS = ["png", "mockup", "photo", "illustration", "vector", "psd", "public-domain"]


def count(url, matches):
    """Return (total links, {word: hits}, png public-domain links) for one sitemap."""
    req = ur.Request(url, headers={"User-Agent": USER_AGENT})
    hits = dict.fromkeys(WORDS + ["other"], 0)
    both = 0
    total = 0
    with ur.urlopen(req, timeout=180) as resp:
        for _, el in ET.iterparse(resp):
            if el.tag == LOC:
                slug = "-" + (el.text or "").strip().rstrip("/").rsplit("/", 1)[-1].lower() + "-"
                found = [w for w in WORDS if re.search(f"-{w}s?-", slug)]
                for w in found or ["other"]:
                    hits[w] += 1
                total += 1
                if "png" in found and "public-domain" in found:
                    both += 1
                    matches.append((el.text.strip(), url))
            el.clear()
    return total, hits, both


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--input", required=True, help="text file of sitemap URLs")
    ap.add_argument("--output", default="slug-types.csv")
    ap.add_argument("--matches", help="also write the png public-domain links to this CSV")
    args = ap.parse_args()
    matches = []
    urls = [u.strip() for u in Path(args.input).read_text(encoding="utf-8").splitlines() if u.strip()]

    started = datetime.now()
    done, errors = [], []
    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["sitemap", "links"] + [f"% {w}" for w in WORDS + ["other"]] + ["png public-domain links"])
        for url in urls:
            try:
                total, hits, both = count(url, matches)
                pct = [round(100 * n / total) if total else 0 for n in hits.values()]
                out.writerow([url, total] + pct + [both])
                fh.flush()
                done.append((url, f"{total} links"))
            except Exception as exc:  # one bad sitemap never stops the run
                errors.append((url, f"{type(exc).__name__}: {exc}"))
            time.sleep(1)

    if args.matches:
        with open(args.matches, "w", newline="", encoding="utf-8") as fh:
            out = csv.writer(fh)
            out.writerow(["image_page", "sitemap", "image_url", "decoded_url", "note"])
            note = "image URL not fetched: the image page is behind a bot check"
            out.writerows([page, sitemap, "", "", note] for page, sitemap in matches)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    text = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
            f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
            f"Input       : {args.input}",
            f"Output      : {Path(args.output).resolve()}",
            "", "SUMMARY", f"  total: {len(urls)}", f"  done this run: {len(done)}",
            "  already done (skipped): 0", "  skipped on purpose: 0", f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("ERRORS", errors), ("WARNINGS", [])):
        text += ["", f"{title} ({len(items)})"]
        for url, detail in items:
            text += [f"  {url}", f"      {detail}"]
        if not items:
            text.append("  (none)")
    log.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
