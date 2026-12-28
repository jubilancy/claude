#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# ///
"""
flickr_csv.py - one metadata CSV for every Flickr URL in url.txt, no API key needed

Uses Flickr's public oEmbed endpoint and feeds, so no Flickr Pro or key is required.
- Photo URL (or flic.kr short link): one row.
- Album or photostream URL: one row per photo, but Flickr's feeds return only
  the newest or first 20. These are listed under WARNINGS in the log.
- Anything else oEmbed accepts (such as a group): one row about that page.
URLs are picked out of the text anywhere on a line. A CSV that already exists
is skipped unless --force is given. Every run writes
results-log-{timestamp}.txt in the current folder.

Usage:
    uv run scripts/web/flickr_csv.py                      # reads ./url.txt, writes ./flickr-csv/
    uv run scripts/web/flickr_csv.py links.txt -o out     # other input and output folder
    uv run scripts/web/flickr_csv.py --force              # redo existing CSVs
"""

import argparse
import csv
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse as up
import urllib.request as ur
from datetime import datetime
from pathlib import Path

USER_AGENT = "flickr-csv/1.0 (personal bookmark tooling)"
DELAY = 0.5
URL_RE = re.compile(r"https?://(?:www\.)?(?:flickr\.com|flic\.kr)/[^\s<>\"'\)\]\|,]+", re.I)
COLUMNS = ["input_url", "photo_url", "type", "title", "author", "author_url", "license",
           "license_url", "width", "height", "image_url", "thumbnail_url",
           "date_taken", "date_published", "tags", "description"]


def fetch(url: str) -> str:
    for attempt in range(5):
        try:
            with ur.urlopen(ur.Request(url, headers={"User-Agent": USER_AGENT}), timeout=40) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or attempt == 4:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 4:
                raise
        time.sleep(5 * 2 ** attempt)
    raise RuntimeError("unreachable")


def oembed(url: str) -> dict:
    time.sleep(DELAY)
    qs = up.urlencode({"url": url, "format": "json"})
    return json.loads(fetch(f"https://www.flickr.com/services/oembed/?{qs}"))


def feed(name: str, **params) -> list:
    time.sleep(DELAY)
    qs = up.urlencode({**params, "format": "json", "nojsoncallback": 1})
    text = fetch(f"https://www.flickr.com/services/feeds/{name}.gne?{qs}")
    # Flickr escapes apostrophes as \' which is not valid JSON
    text = re.sub(r"(?<!\\)((?:\\\\)*)\\'", r"\1'", text)
    return json.loads(text, strict=False)["items"]


def nsid(owner: str) -> str:
    """Feeds need the numeric account id (123@N00), not the name in the URL."""
    if "@N" in owner:
        return owner
    found = re.search(r"\d+@N\d+", oembed(f"https://www.flickr.com/photos/{owner}/").get("html", ""))
    if not found:
        raise RuntimeError(f"could not find the account id for {owner!r}")
    return found.group(0)


def clean(value) -> str:
    """Drop invisible direction marks and stop spreadsheets running cells as formulas."""
    s = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", "" if value is None else str(value)).strip()
    return "'" + s if s.startswith(("=", "+", "-", "@")) else s


def plain(description: str) -> str:
    # feed descriptions start with "<p>X posted a photo:</p>" and the thumbnail
    s = re.sub(r"<p>\s*<a [^>]*>[^<]*</a> posted a (?:photo|video):\s*</p>", "", description or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return " ".join(html.unescape(s).split())


def embed_row(url: str, data: dict) -> dict:
    return {
        "input_url": url,
        "photo_url": data.get("web_page"),
        "type": data.get("flickr_type"),
        "title": data.get("title"),
        "author": data.get("author_name"),
        "author_url": data.get("author_url"),
        "license": data.get("license"),
        "license_url": data.get("license_url"),
        "width": data.get("width"),
        "height": data.get("height"),
        "image_url": data.get("url") if data.get("flickr_type") == "photo" else "",
        "thumbnail_url": data.get("thumbnail_url"),
    }


def collect(url: str, warnings: list) -> list:
    parts = [p for p in up.urlsplit(url).path.split("/") if p]
    items = None
    if len(parts) >= 4 and parts[0] == "photos" and parts[2] in ("albums", "sets"):
        items = feed("photoset", set=parts[3], nsid=nsid(parts[1]))
    elif len(parts) == 2 and parts[0] == "photos" and parts[1] != "tags":
        items = feed("photos_public", id=nsid(parts[1]))
    if items is None:
        return [embed_row(url, oembed(url))]
    if not items:
        raise RuntimeError("the feed returned no photos")
    if len(items) >= 20:
        warnings.append((url, "feed limit reached: only 20 photos; the page may hold more"))
    rows = []
    for item in items:
        # the feed link carries an /in/... suffix that is not part of the photo URL
        link = item["link"].split("/in/")[0]
        row = {"input_url": url, "photo_url": link, "type": "photo", "title": item.get("title")}
        try:
            row = embed_row(url, oembed(link))
        except Exception as e:  # keep the feed data for this photo
            warnings.append((link, f"no size or license: {e}"))
        row.update(date_taken=item.get("date_taken"), date_published=item.get("published"),
                   tags=item.get("tags"), description=plain(item.get("description")))
        rows.append(row)
    return rows


def csv_name(url: str) -> str:
    parts = up.urlsplit(url)
    slug = re.sub(r"[^A-Za-z0-9@_-]+", "_", parts.path).strip("_") or "home"
    return ("short_" if parts.netloc.lower() == "flic.kr" else "") + slug[:150] + ".csv"


def section(title: str, items: list) -> list:
    lines = ["", f"{title} ({len(items)})"]
    for source, detail in items:
        lines += [f"  {source}", f"      {detail}"]
    return lines if items else lines + ["  (none)"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("input", nargs="?", type=Path, default=Path("url.txt"))
    ap.add_argument("-o", "--outdir", type=Path, default=Path("flickr-csv"))
    ap.add_argument("--force", action="store_true", help="redo existing CSVs")
    a = ap.parse_args()

    start = datetime.now()
    log_path = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    written, skipped, errors, warnings, urls = [], [], [], [], []
    try:
        text = a.input.read_text(encoding="utf-8-sig")
        urls = list(dict.fromkeys(u.rstrip(".;:") for u in URL_RE.findall(text)))
        if not urls:
            errors.append((str(a.input), "no Flickr URLs found"))
        a.outdir.mkdir(parents=True, exist_ok=True)
    except (OSError, UnicodeError) as e:
        errors.append((str(a.input), str(e)))

    for i, url in enumerate(urls, 1):
        print(f"[{i}/{len(urls)}] {url}")
        try:
            out = a.outdir / csv_name(url)
            if out.exists() and not a.force:
                skipped.append((url, str(out)))
                continue
            rows = collect(url, warnings)
            with out.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, COLUMNS)
                w.writeheader()
                w.writerows({k: clean(r.get(k)) for k in COLUMNS} for r in rows)
            written.append((url, f"{out} ({len(rows)} rows)"))
        except Exception as e:
            errors.append((url, f"{type(e).__name__}: {e}"))

    end = datetime.now()
    lines = [
        "flickr_csv results log",
        f"Run started : {start:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).total_seconds():.0f}s)",
        f"Input       : {a.input.resolve()}",
        f"Output      : {a.outdir.resolve()}",
        "",
        "SUMMARY",
        f"  total: {len(urls)}",
        f"  done this run: {len(written)}",
        f"  already done (skipped): {len(skipped)}",
        "  skipped on purpose: 0",
        f"  errors: {len(errors)}",
    ]
    lines += section("SUCCESSFUL: WRITTEN", written)
    lines += section("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", skipped)
    lines += section("ERRORS", errors)
    lines += section("WARNINGS", warnings)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(written)} written, {len(skipped)} skipped, {len(errors)} errors. Log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
