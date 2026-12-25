#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
list_from_links.py - Rawpixel image page links -> list CSV and a urls.txt for rp-downloader.py.

What it does:
- Reads a CSV with image_page (and sitemap) columns.
- Writes imageId,title_from_url,url,sitemap. The title is the URL slug with
  dashes turned into spaces, not the title shown on the page.
- Writes the same links one per line, ready for rp-downloader.py.
- Makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/rawpixel/list_from_links.py links.csv
    uv run scripts/rawpixel/list_from_links.py links.csv --output list.csv --urls urls.txt
"""

import argparse
import csv
import re
from datetime import datetime
from pathlib import Path

PAGE_RE = re.compile(r"/image/(\d+)(?:/([^/?#]*))?")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("input")
    ap.add_argument("--output", default="rawpixel-list.csv")
    ap.add_argument("--urls", default="urls.txt")
    args = ap.parse_args()

    started = datetime.now()
    done, dupes, errors, seen = [], [], [], set()
    with open(args.input, newline="", encoding="utf-8-sig") as src, \
            open(args.output, "w", newline="", encoding="utf-8") as out_fh, \
            open(args.urls, "w", encoding="utf-8") as url_fh:
        out = csv.writer(out_fh)
        out.writerow(["imageId", "title_from_url", "url", "sitemap"])
        for row in csv.DictReader(src):
            url = (row.get("image_page") or "").strip()
            found = PAGE_RE.search(url)
            if not found:
                errors.append((url or "(empty row)", "not an image page link"))
            elif url in seen:
                dupes.append((url, "repeated link"))
            else:
                seen.add(url)
                title = (found[2] or "").replace("-", " ")
                out.writerow([found[1], title, url, row.get("sitemap", "")])
                url_fh.write(url + "\n")
                done.append((url, title))

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    text = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
            f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
            f"Input       : {Path(args.input).resolve()}",
            f"Output      : {Path(args.output).resolve()}, {Path(args.urls).resolve()}",
            "", "SUMMARY", f"  total: {len(done) + len(dupes) + len(errors)}",
            f"  done this run: {len(done)}", "  already done (skipped): 0",
            f"  skipped on purpose: {len(dupes)}", f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("SKIPPED ON PURPOSE: repeated link", dupes),
                         ("ERRORS", errors), ("WARNINGS", [])):
        text += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            text += [f"  {item}", f"      {detail}"]
        if not items:
            text.append("  (none)")
    log.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"{len(done)} rows, {len(dupes)} repeats, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
