#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
sourcelibrary_gallery_csv.py - Export a Source Library gallery search to CSV.

Takes a gallery URL such as https://sourcelibrary.org/gallery?type=emblem, pages
through the matching /api/gallery results, and writes one row per image. Rows are
de-duplicated on (pageId, detectionIndex). Anonymous use is limited to 60 requests
an hour, so a 429 makes the script wait (as Retry-After says) and carry on.
Writes results-log-{timestamp}.txt in the current folder on every run.

Usage:
    uv run scripts/web/sourcelibrary_gallery_csv.py "https://sourcelibrary.org/gallery?type=emblem"
    uv run scripts/web/sourcelibrary_gallery_csv.py "https://sourcelibrary.org/gallery?type=emblem" --output emblems.csv
"""

import argparse
import csv
import json
import time
import urllib.error
import urllib.parse as up
import urllib.request as ur
from datetime import datetime
from pathlib import Path

USER_AGENT = "gallery-csv/1.0 (personal research tooling)"
PAGE_SIZE = 200
DELAY_SECONDS = 2.0
MAX_RETRIES = 8
SITE = "https://sourcelibrary.org"
COLUMNS = ["title", "author", "year", "page", "type", "source", "description",
           "museum_description", "subjects", "figures", "symbols", "style", "technique",
           "iconclass", "image_url", "record_url", "book_url", "iiif_manifest"]


def fetch(url):
    for attempt in range(MAX_RETRIES):
        try:
            with ur.urlopen(ur.Request(url, headers={"User-Agent": USER_AGENT}), timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == MAX_RETRIES - 1:
                raise
            wait = int(e.headers.get("Retry-After") or 0) or 30 * 2 ** attempt
        except (urllib.error.URLError, TimeoutError):
            if attempt == MAX_RETRIES - 1:
                raise
            wait = 15 * 2 ** attempt
        print(f"  waiting {wait}s before retrying", flush=True)
        time.sleep(wait)


def join(value):
    if isinstance(value, list):
        return "; ".join(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in value)
    return value or ""


def row(item):
    meta = item.get("metadata") or {}
    art = item.get("source") == "artwork"
    record = (SITE + item["link"]) if item.get("link") else \
        f"{SITE}/gallery/image/{item['pageId']}-{item['detectionIndex']}"
    return {
        "title": item.get("bookTitle", ""),
        "author": item.get("author", ""),
        "year": item.get("year", ""),
        "page": "" if art else item.get("pageNumber", ""),
        "type": item.get("type", ""),
        "source": item.get("source", ""),
        "description": item.get("description", ""),
        "museum_description": item.get("museumDescription", ""),
        **{k: join(meta.get(k)) for k in ("subjects", "figures", "symbols", "style", "technique", "iconclass")},
        "image_url": item.get("extractedUrl") or item.get("imageUrl", ""),
        "record_url": record,
        "book_url": record if art else f"{SITE}/book/{item['bookId']}?page={item.get('pageNumber', '')}",
        "iiif_manifest": item.get("iiifManifest", ""),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("url", help="a sourcelibrary.org/gallery URL with its filters")
    ap.add_argument("--output", default="sourcelibrary-gallery.csv")
    args = ap.parse_args()

    started = datetime.now()
    log_path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    filters = [(k, v) for k, v in up.parse_qsl(up.urlsplit(args.url).query) if k not in ("limit", "offset")]
    written, duplicates, errors, warnings = 0, [], [], []
    seen, total = set(), 0

    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        # The mixed listing drops illustrations between pages, so page each source on its own.
        wanted = dict(filters).get("source")
        for source in [wanted] if wanted else ["illustration", "artwork"]:
            query = [p for p in filters if p[0] != "source"] + [("source", source)]
            offset, subtotal = 0, None
            while subtotal is None or offset < subtotal:
                url = f"{SITE}/api/gallery?" + up.urlencode(query + [("limit", PAGE_SIZE), ("offset", offset)])
                offset += PAGE_SIZE
                try:
                    data = fetch(url)
                except Exception as e:  # one bad page never stops the run
                    errors.append((url, str(e)))
                    if subtotal is None:
                        break
                    continue
                if subtotal is None:
                    subtotal = data.get("total", 0)
                    total += subtotal
                items = data.get("items") or []
                if not items:
                    break
                for item in items:
                    key = (item.get("pageId"), item.get("detectionIndex"))
                    if key in seen:
                        duplicates.append((f"{key[0]}-{key[1]}", "returned twice by the API"))
                        continue
                    seen.add(key)
                    try:
                        writer.writerow(row({**item, "source": source}))
                        written += 1
                    except Exception as e:
                        errors.append((f"{key[0]}-{key[1]}", str(e)))
                f.flush()
                print(f"  {source}: {written}/{total}", flush=True)
                time.sleep(DELAY_SECONDS)

    if total and written != total:
        warnings.append((args.url, f"site reports {total} results, {written} unique rows written"))

    finished = datetime.now()

    def section(heading, entries):
        lines = [f"{heading} ({len(entries)})"]
        lines += [f"  {a}\n    {b}" for a, b in entries] or ["  (none)"]
        return "\n".join(lines) + "\n"

    log_path.write_text("\n".join([
        f"Run started : {started:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
        f"Input : {args.url}",
        f"Output: {Path(args.output).resolve()}",
        "",
        "SUMMARY",
        f"  total: {total}",
        f"  done this run: {written}",
        "  already done (skipped): 0",
        f"  skipped on purpose: {len(duplicates)}",
        f"  errors: {len(errors)}",
        "",
        section("SUCCESSFUL: WRITTEN", [(f"{args.url}", f"{written} rows")] if written else []),
        section("SKIPPED ON PURPOSE: duplicate", duplicates),
        section("ERRORS", errors),
        section("WARNINGS", warnings),
    ]), encoding="utf-8")
    print(f"Wrote {written} rows to {args.output}\nLog: {log_path.resolve()}")


if __name__ == "__main__":
    main()
