#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
cutouts_to_csv.py - saved assemblage.rocks category pages (markdown) -> CSVs for Google Sheets.

What it does:
- One row per image: category (from the file name), title, collection, item ID,
  image link and item page link. An image saved in several categories gets one
  row with the categories joined.
- categories.csv: every ?set= link, with the cover image from the guide file.
- Writes text that is not an image to left-out.csv.
- With --check, asks each image link for its headers and records the status.
  Otherwise it makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/tumblr/cutouts_to_csv.py cutouts/*.md
    uv run scripts/tumblr/cutouts_to_csv.py cutouts/*.md --check
"""

import argparse
import csv
import re
import urllib.parse as up
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

TITLE = r"!\[((?:\\.|[^\[\]]|\[(?:[^\[\]]|\[[^\[\]]*\])*\])*)\]\((\S+?)\)"
IMAGE = re.compile(rf"\[{TITLE}\]\((\S+?)\)|{TITLE}")
SET_URL = re.compile(r"https://assemblage\.rocks/explore\?set=\S+")


def status(url):
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "link-check"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return str(reply.status)
    except Exception as exc:  # any failure is a result, not a crash
        return str(getattr(exc, "code", type(exc).__name__))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--check", action="store_true", help="check that each image link answers")
    args = ap.parse_args()

    started = datetime.now()
    images, sets, covers = {}, {}, {}
    dupes, errors, left = [], [], []
    for name in args.files:
        path = Path(name)
        category = path.stem.replace("+", " ")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:  # one bad file never stops the run
            errors.append((name, str(exc)))
            continue
        for url in SET_URL.findall(text):
            sets[up.parse_qs(up.urlsplit(url).query)["set"][0]] = url
        if category == "cut outs guide":
            for found in re.finditer(r"!\[\]\((\S+?)\)([A-Z][^!\[]*?)(?=Cut-outs only|!\[|$)", text, re.M):
                covers[found[2].strip()] = found[1]
            continue
        for found in IMAGE.finditer(text):
            title, image, item = (found[1], found[2], found[3]) if found[2] else (found[4], found[5], "")
            key = item or image
            if key in images:
                dupes.append((key, f"also in {category}"))
                if category not in images[key][0]:
                    images[key][0].append(category)
                continue
            ident = up.parse_qs(up.urlsplit(item).query).get("item", [""])[0]
            images[key] = [[category], re.sub(r"\\(.)", r"\1", title), ident.split("-")[0], ident, image, item]
        for line in SET_URL.sub("", IMAGE.sub("", text)).splitlines():
            if line.strip():
                left.append((line.strip(), path.name))

    rows = [["; ".join(r[0]), *r[1:]] for r in images.values()]
    results = [""] * len(rows)
    if args.check:
        with ThreadPoolExecutor(16) as pool:
            results = list(pool.map(status, [r[4] for r in rows]))
    bad = [(r[4], f"answered {s}") for r, s in zip(rows, results) if s not in ("", "200")]

    outputs = [
        ("cutouts.csv", ["category", "title", "collection", "item_id", "image_url", "item_url", "link_status"],
         [r + [s] for r, s in zip(rows, results)]),
        ("categories.csv", ["category", "url", "cover_image_url"],
         [[c, u, covers.get(c, "")] for c, u in sets.items()]),
        ("left-out.csv", ["excluded_text", "file"], left),
    ]
    for out_path, header, data in outputs:
        with open(out_path, "w", newline="", encoding="utf-8") as fh:
            out = csv.writer(fh)
            out.writerow(header)
            out.writerows(data)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {', '.join(args.files)}",
              f"Output      : {', '.join(str(Path(o[0]).resolve()) for o in outputs)}",
              "", "SUMMARY", f"  total: {len(rows) + len(dupes)}", f"  done this run: {len(rows)}",
              "  already done (skipped): 0", f"  skipped on purpose: {len(dupes)}",
              f"  errors: {len(errors)}"]
    for heading, items in (("SUCCESSFUL: WRITTEN", [(r[4], r[1]) for r in rows]),
                           ("SKIPPED ON PURPOSE: repeated image", dupes),
                           ("ERRORS", errors), ("WARNINGS", bad)):
        report += ["", f"{heading} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"{len(rows)} images, {len(dupes)} repeats, {len(sets)} categories, {len(covers)} covers, "
          f"{len(left)} left out, {len(bad)} bad links, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
