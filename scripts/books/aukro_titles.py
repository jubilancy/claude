#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["requests"]
# ///
"""
aukro_titles.py - Aukro.cz listing URLs -> full book titles (from each page's <title>).

What it does:
- Reads URLs from a text file (one per line, # comments ok).
- Keeps only listing URLs (slug ending in a long numeric id) and /lp/ landing
  pages; everything else (cart, categories, info pages, other sites) is
  skipped on purpose and listed in the log.
- Fetches each page and reads its <title>, which holds the full listing title
  (the URL slug is truncated). Writes a CSV: url, slug_title, page_title.
- Skips URLs already in the output CSV before any request (use --force to redo).
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/books/aukro_titles.py urls.txt
    uv run scripts/books/aukro_titles.py urls.txt --output titles.csv --force
"""

import argparse
import csv
import html
import re
import time
from datetime import datetime
from pathlib import Path

import requests

UA = {"User-Agent": "Mozilla/5.0"}
LISTING = re.compile(r"^https://aukro\.cz/[^/?#]+-\d{9,}$")
LANDING = re.compile(r"^https://aukro\.cz/lp/[^/?#]+$")
TITLE = re.compile(r"<title>(.*?)</title>", re.S)


def section(title, items):
    lines = ["", f"{title} ({len(items)})"]
    lines += ["  (none)"] if not items else [x for i, d in items for x in (f"  {i}", f"      {d}")]
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--output", default="aukro-titles.csv")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    started = datetime.now()
    out = Path(a.output)
    done = {}
    if out.exists() and not a.force:
        with out.open(encoding="utf-8", newline="") as f:
            done = {r["url"]: r for r in csv.DictReader(f)}

    urls = [u.strip().split()[0] for u in Path(a.input).read_text(encoding="utf-8").splitlines()
            if u.strip() and not u.startswith("#")]
    written, already, skipped, errors = [], [], [], []
    rows = dict(done)
    sess = requests.Session()
    sess.headers.update(UA)
    for url in dict.fromkeys(urls):
        if not (LISTING.match(url) or LANDING.match(url)):
            skipped.append((url, "not a listing or landing page"))
            continue
        if url in done:
            already.append((url, done[url]["page_title"]))
            continue
        try:
            r = sess.get(url, timeout=30)
            r.raise_for_status()
            m = TITLE.search(r.text)
            title = re.sub(r"\s*\|\s*Aukro\.cz\s*$", "", html.unescape(m.group(1)).strip()) if m else ""
            if not title:
                raise ValueError("no <title> found")
            slug = re.sub(r"-\d{9,}$", "", url.rsplit("/", 1)[1]).replace("-", " ")
            rows[url] = {"url": url, "slug_title": slug, "page_title": title}
            written.append((url, title))
        except Exception as e:  # one failure never stops the run
            errors.append((url, f"{type(e).__name__}: {e}"[:200]))
        time.sleep(0.5)

    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["url", "slug_title", "page_title"])
        w.writeheader()
        w.writerows(rows.values())

    finished = datetime.now()
    log = f"results-log-{started:%Y-%m-%d_%H%M%S}.txt"
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} (duration {finished - started})",
             f"Input : {a.input}", f"Output: {out}", "", "SUMMARY",
             f"  total                 : {len(set(urls))}", f"  done this run         : {len(written)}",
             f"  already done (skipped): {len(already)}", f"  skipped on purpose    : {len(skipped)}",
             f"  errors                : {len(errors)}"]
    lines += section("SUCCESSFUL: WRITTEN", written)
    lines += section("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already)
    lines += section("SKIPPED ON PURPOSE: not a listing or landing page", skipped)
    lines += section("ERRORS", errors)
    lines += section("WARNINGS", [])
    Path(log).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out} ({len(written)} new). Results log: {log}")


if __name__ == "__main__":
    main()
