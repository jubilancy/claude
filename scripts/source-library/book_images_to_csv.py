#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
book_images_to_csv.py - one Source Library book + a notes CSV -> a gallery CSV, one row per image.

What it does:
- Reads the book's public IIIF manifest for its title, author, year, place,
  publisher, original source, and the full page scan of each page.
- Joins it to a notes CSV written by hand or by Claude (one row per picture:
  scan_page, printed_page, title, kind, section, person, description, tags,
  page_text, citation_link, listed_image_url).
- image_url is the picture the site has already cut out (listed_image_url) when
  there is one, and the full page scan when there is not. image_type says which.
- Asks each image link for its headers and records the answer in link_status.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/source-library/book_images_to_csv.py BOOK_ID BOOK_SLUG notes.csv out.csv
    uv run scripts/source-library/book_images_to_csv.py BOOK_ID BOOK_SLUG notes.csv out.csv --about "Book description"
"""

import argparse
import csv
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

SITE = "https://sourcelibrary.org"
HEADERS = {"User-Agent": "curl/8.5.0"}
COLUMNS = ["file_name", "title", "person", "kind", "section", "description", "tags", "image_url", "image_type",
           "page_image_url", "thumbnail_url", "link", "citation_link", "scan_page", "printed_page", "page_text",
           "book_title", "author", "year", "place", "publisher", "book_description", "book_url", "original_scan",
           "license", "link_status"]


def status(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers=HEADERS), timeout=30) as reply:
            kind = reply.headers.get("content-type", "")
            return str(reply.status) if kind.startswith("image/") else f"not an image: {kind}"
    except Exception as exc:  # any failure is a result, not a crash
        return str(getattr(exc, "code", type(exc).__name__))


def first(value):
    return next(iter(value.values()))[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("book_id")
    ap.add_argument("slug")
    ap.add_argument("notes")
    ap.add_argument("output")
    ap.add_argument("--about", default="", help="book description, repeated on each row")
    args = ap.parse_args()

    started = datetime.now()
    rows, errors, warnings, meta, scans = [], [], [], {}, {}
    manifest_url = f"{SITE}/api/iiif/{args.book_id}/manifest"
    book_url = f"{SITE}/book/{args.slug}"
    try:
        with urllib.request.urlopen(urllib.request.Request(manifest_url, headers=HEADERS), timeout=60) as reply:
            manifest = json.load(reply)
        meta = {first(m["label"]): first(m["value"]) for m in manifest["metadata"]}
        meta["Title"] = first(manifest["label"])
        for canvas in manifest["items"]:
            scans[canvas["id"].rsplit("/p", 1)[1]] = canvas["items"][0]["items"][0]["body"]["id"]
        with open(args.notes, newline="", encoding="utf-8-sig") as fh:
            notes = list(csv.DictReader(fh))
    except Exception as exc:
        errors.append((manifest_url, f"could not read the manifest or notes: {exc}"))
        notes = []

    source = re.search(r'href="([^"]+)"', meta.get("Source", ""))
    for note in notes:
        page = note["scan_page"]
        try:
            scan = scans[page]
        except KeyError:
            errors.append((f"page {page}", "not in the manifest"))
            continue
        listed = note["listed_image_url"]
        name = re.sub(r"[^a-z0-9]+", "-", note["title"].lower()).strip("-")
        rows.append({
            **{k: note[k] for k in ("title", "person", "kind", "section", "description", "tags", "citation_link",
                                    "scan_page", "printed_page", "page_text")},
            "file_name": f"{int(page):04d}-{name}.jpg",
            "image_url": listed or scan,
            "image_type": "cropped picture" if listed else "full page scan",
            "page_image_url": scan,
            "thumbnail_url": scan.replace(".jpg", "-thumb.jpg"),
            "link": f"{book_url}?page={page}",
            "book_title": meta["Title"], "author": meta.get("Author", ""), "year": meta.get("Date", ""),
            "place": meta.get("Place of Publication", ""),
            "publisher": meta.get("Publisher", "").replace("|", "; "),
            "book_description": args.about, "book_url": book_url,
            "original_scan": source[1] if source else "",
            "license": re.sub(r"<[^>]+>", "", meta.get("License", "")),
        })

    urls = sorted({r[k] for r in rows for k in ("image_url", "page_image_url", "thumbnail_url")})
    with ThreadPoolExecutor(8) as pool:
        answers = dict(zip(urls, pool.map(status, urls)))
    warnings += [(u, f"answered {a}") for u, a in answers.items() if a != "200"]
    for row in rows:
        row["link_status"] = answers[row["image_url"]]

    if rows:
        with open(args.output, "w", newline="", encoding="utf-8-sig") as fh:
            out = csv.DictWriter(fh, COLUMNS)
            out.writeheader()
            out.writerows(rows)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {manifest_url}, {args.notes}",
              f"Output      : {Path(args.output).resolve()}",
              "", "SUMMARY", f"  total: {len(notes)}", f"  done this run: {len(rows)}",
              "  already done (skipped): 0", "  skipped on purpose: 0", f"  errors: {len(errors)}"]
    for heading, items in (("SUCCESSFUL: WRITTEN", [(r["image_url"], r["title"]) for r in rows]),
                           ("ERRORS", errors), ("WARNINGS", warnings)):
        report += ["", f"{heading} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows, {len(urls)} image links checked, {len(warnings)} bad, {len(errors)} errors\n"
          f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
