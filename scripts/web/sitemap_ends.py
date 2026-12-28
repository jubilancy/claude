#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
sitemap_ends.py - first link, last link and link count for each sitemap URL.

What it does:
- Reads sitemap URLs from the command line or from a text file (one per line,
  a leading "Sitemap:" as in robots.txt is ignored).
- Streams each XML sitemap (gzip too) and keeps only the first and last <loc>
  plus a count, so nothing is saved to disk.
- Writes a CSV, one row per sitemap, as it goes.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/web/sitemap_ends.py https://example.com/sitemap.xml
    uv run scripts/web/sitemap_ends.py --input sitemaps.txt --output sitemap-ends.csv
"""

import argparse
import csv
import gzip
import time
import urllib.request as ur
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

USER_AGENT = "sitemap-ends/1.0"
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def ends(url):
    """Return (kind, count, first, last) for one sitemap."""
    req = ur.Request(url, headers={"User-Agent": USER_AGENT})
    with ur.urlopen(req, timeout=180) as resp:
        stream = resp
        if url.endswith(".gz") or resp.headers.get("Content-Encoding") == "gzip":
            stream = gzip.GzipFile(fileobj=resp)
        first = last = ""
        count = 0
        root = None
        for event, el in ET.iterparse(stream, events=("start", "end")):
            if root is None:
                root = el
            if event == "end" and el.tag in (NS + "url", NS + "sitemap"):
                loc = (el.findtext(NS + "loc") or "").strip()
                if loc:
                    first = first or loc
                    last = loc
                    count += 1
                root.clear()
    kind = "sitemap index" if root.tag == NS + "sitemapindex" else "url list"
    return kind, count, first, last


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--input", help="text file of sitemap URLs")
    ap.add_argument("--output", default="sitemap-ends.csv")
    args = ap.parse_args()

    lines = list(args.urls)
    if args.input:
        lines += Path(args.input).read_text(encoding="utf-8").splitlines()
    urls = []
    skipped = []
    for line in lines:
        url = line.strip().removeprefix(":").strip().removeprefix("Sitemap:").strip()
        if not url:
            continue
        if url in urls:
            skipped.append((url, "listed twice"))
        else:
            urls.append(url)

    started = datetime.now()
    done, errors, warnings = [], [], []
    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["sitemap", "type", "links", "first_link", "last_link"])
        for url in urls:
            try:
                kind, count, first, last = ends(url)
                out.writerow([url, kind, count, first, last])
                fh.flush()
                done.append((url, f"{count} links"))
                if not count:
                    warnings.append((url, "no <loc> entries found"))
                print(f"{count:>7}  {url}")
            except Exception as exc:  # one bad sitemap never stops the run
                out.writerow([url, "error", "", "", ""])
                errors.append((url, f"{type(exc).__name__}: {exc}"))
                print(f"  ERROR  {url}: {exc}")
            time.sleep(1)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    text = [
        f"Run started : {started:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
        f"Input       : {args.input or 'command line'}",
        f"Output      : {Path(args.output).resolve()}",
        "",
        "SUMMARY",
        f"  total: {len(urls) + len(skipped)}",
        f"  done this run: {len(done)}",
        "  already done (skipped): 0",
        f"  skipped on purpose: {len(skipped)}",
        f"  errors: {len(errors)}",
    ]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("SKIPPED ON PURPOSE: duplicate", skipped),
                         ("ERRORS", errors), ("WARNINGS", warnings)):
        text += ["", f"{title} ({len(items)})"]
        for url, detail in items:
            text += [f"  {url}", f"      {detail}"]
        if not items:
            text.append("  (none)")
    log.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
