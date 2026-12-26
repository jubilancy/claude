#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
book_images_to_csv.py - add one Source Library book's pictures to the running source-library.csv.

What it does:
- Reads the book's public IIIF manifest for its title, author, year, place,
  publisher, original source, and the full page scan of each page.
- Joins it to a notes CSV written by hand or by Claude (one row per picture:
  scan_page, printed_page, title, kind, section, person, description, tags,
  page_text, citation_link, listed_image_url, crop).
- image_url is the picture the site has already cut out (listed_image_url), or a
  crop link made by the Internet Archive from the original scan (crop is an IIIF
  region such as pct:17,15,60,55), or the full page scan when there is neither.
  image_type says which. Crop links need no upload or hosting.
- Writes source-library.csv (one row per picture) and
  source-library-exclusions.csv (the uncropped full page scans) in the output
  folder. Rows of other books in those files are kept. Rows of the same book are
  replaced, so a book can be run again.
- Asks each image link for its headers and records the answer in link_status.
- With --images FOLDER, also saves each picture there under its file_name.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/source-library/book_images_to_csv.py BOOK_ID BOOK_SLUG notes.csv OUTPUT_FOLDER
    uv run scripts/source-library/book_images_to_csv.py BOOK_ID BOOK_SLUG notes.csv OUTPUT_FOLDER --about "Book description"
    uv run scripts/source-library/book_images_to_csv.py BOOK_ID BOOK_SLUG notes.csv OUTPUT_FOLDER --images pictures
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
CROP_WIDTH = 1600
COLUMNS = ["book_title", "file_name", "title", "person", "kind", "section", "description", "tags", "image_url",
           "image_type", "link", "citation_link", "scan_page", "printed_page", "page_text", "author", "year", "place",
           "publisher", "book_description", "book_url", "original_scan", "license", "link_status"]
EXCLUDED = ["book_title", "title", "image_url", "reason", "link", "scan_page", "printed_page", "book_url",
            "link_status"]


def fetch(url, method="GET"):
    return urllib.request.urlopen(urllib.request.Request(url, method=method, headers=HEADERS), timeout=90)


def status(url):
    for attempt in range(3):
        try:
            with fetch(url, "HEAD") as reply:
                kind = reply.headers.get("content-type", "")
                return str(reply.status) if kind.startswith("image/") else f"not an image: {kind}"
        except Exception as exc:  # any failure is a result, not a crash
            answer = str(getattr(exc, "code", type(exc).__name__))
    return answer


def first(value):
    return next(iter(value.values()))[0]


def merge(path, columns, rows, book_url):
    """Replace this book's rows in a running CSV and keep every other row and any extra column."""
    kept = []
    if path.exists():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            columns = columns + [c for c in reader.fieldnames or [] if c not in columns]
            kept = [r for r in reader if r["book_url"] != book_url]
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        out = csv.DictWriter(fh, columns, restval="")
        out.writeheader()
        out.writerows(kept + rows)
    return len(kept)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("book_id")
    ap.add_argument("slug")
    ap.add_argument("notes")
    ap.add_argument("folder")
    ap.add_argument("--about", default="", help="book description, repeated on each row")
    ap.add_argument("--images", help="folder to save the pictures in")
    args = ap.parse_args()

    started = datetime.now()
    rows, excluded, errors, warnings, meta, scans, crops = [], [], [], [], {}, {}, {}
    manifest_url = f"{SITE}/api/iiif/{args.book_id}/manifest"
    book_url = f"{SITE}/book/{args.slug}"
    folder = Path(args.folder)
    main_csv, excluded_csv = folder / "source-library.csv", folder / "source-library-exclusions.csv"
    source, notes = "", []
    try:
        with fetch(manifest_url) as reply:
            manifest = json.load(reply)
        meta = {first(m["label"]): first(m["value"]) for m in manifest["metadata"]}
        meta["Title"] = first(manifest["label"])
        for canvas in manifest["items"]:
            scans[canvas["id"].rsplit("/p", 1)[1]] = canvas["items"][0]["items"][0]["body"]["id"]
        with open(args.notes, newline="", encoding="utf-8-sig") as fh:
            notes = list(csv.DictReader(fh))
        found = re.search(r'href="([^"]+)"', meta.get("Source", ""))
        source = found[1] if found else ""
        if any(n.get("crop") for n in notes):
            item = re.fullmatch(r"https://archive\.org/details/([^/?#]+)", source)
            if not item:
                raise ValueError("crop needs an archive.org source")
            with fetch(f"https://iiif.archive.org/iiif/{item[1]}/manifest.json") as reply:
                canvases = json.load(reply)["items"]
            if len(canvases) != len(scans):
                raise ValueError(f"archive.org has {len(canvases)} pages, Source Library has {len(scans)}")
            crops = {str(n): c["items"][0]["items"][0]["body"]["service"][0]["id"] for n, c in enumerate(canvases, 1)}
    except Exception as exc:
        errors.append((manifest_url, f"could not read the manifests or notes: {exc}"))
        notes = []

    for note in notes:
        page = note["scan_page"]
        if page not in scans:
            errors.append((f"page {page}", "not in the manifest"))
            continue
        name = re.sub(r"[^a-z0-9]+", "-", note["title"].lower()).strip("-")
        if note["listed_image_url"]:
            image, kind = note["listed_image_url"], "cropped by Source Library"
        elif note.get("crop"):
            image, kind = f"{crops[page]}/{note['crop']}/{CROP_WIDTH},/0/default.jpg", "cropped from the Internet Archive scan"
        else:
            image, kind = scans[page], "full page scan"
        shared = {"book_title": meta["Title"], "title": note["title"], "link": f"{book_url}?page={page}",
                  "scan_page": page, "printed_page": note["printed_page"], "book_url": book_url}
        rows.append({
            **shared,
            **{k: note[k] for k in ("person", "kind", "section", "description", "tags", "citation_link", "page_text")},
            "file_name": f"{int(page):04d}-{name}.jpg", "image_url": image, "image_type": kind,
            "author": meta.get("Author", ""), "year": meta.get("Date", ""),
            "place": meta.get("Place of Publication", ""),
            "publisher": meta.get("Publisher", "").replace("|", "; "),
            "book_description": args.about, "original_scan": source,
            "license": re.sub(r"<[^>]+>", "", meta.get("License", "")),
        })
        if image != scans[page]:
            excluded.append({**shared, "image_url": scans[page],
                             "reason": "full page scan; the cropped picture is in source-library.csv"})

    urls = sorted({r["image_url"] for r in rows + excluded})
    with ThreadPoolExecutor(6) as pool:
        answers = dict(zip(urls, pool.map(status, urls)))
    warnings += [(u, f"answered {a}") for u, a in answers.items() if a != "200"]
    for row in rows + excluded:
        row["link_status"] = answers[row["image_url"]]

    kept = 0
    if rows:
        folder.mkdir(parents=True, exist_ok=True)
        kept = merge(main_csv, COLUMNS, rows, book_url)
        merge(excluded_csv, EXCLUDED, excluded, book_url)

    if args.images:
        Path(args.images).mkdir(parents=True, exist_ok=True)

        def save(row):
            try:
                with fetch(row["image_url"]) as reply:
                    (Path(args.images) / row["file_name"]).write_bytes(reply.read())
            except Exception as exc:  # one bad picture never stops the run
                errors.append((row["image_url"], f"not saved: {exc}"))
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(save, rows))

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {manifest_url}, {args.notes}",
              f"Output      : {main_csv.resolve()}, {excluded_csv.resolve()}",
              "", "SUMMARY", f"  total: {len(notes)}", f"  done this run: {len(rows)}",
              f"  already done (rows of other books, kept): {kept}",
              f"  skipped on purpose (full page scans): {len(excluded)}", f"  errors: {len(errors)}"]
    for heading, items in (("SUCCESSFUL: WRITTEN", [(r["image_url"], r["title"]) for r in rows]),
                           ("SKIPPED ON PURPOSE: full page scan, listed in exclusions",
                            [(r["image_url"], r["title"]) for r in excluded]),
                           ("ERRORS", errors), ("WARNINGS", warnings)):
        report += ["", f"{heading} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows, {kept} rows of other books kept, {len(excluded)} exclusions, "
          f"{len(warnings)} bad links, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
