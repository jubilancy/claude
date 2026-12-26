#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
pages_to_csv.py - two saved pages (ACE Double westerns, Reusable Art categories) -> CSVs for Google Sheets.

What it does:
- ACE Double list: one row per book (number, author, title, cover artist, year,
  listing, original title, image link, original cover art link). A cover-artist
  line under a pair applies to both books.
- Reusable Art category table: one row per category (name, description,
  category link, thumbnail link, image page link).
- Writes every line that is not part of an entry to left-out.csv.
- Makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/tumblr/pages_to_csv.py ace.md borders.md
    uv run scripts/tumblr/pages_to_csv.py ace.md --source https://people.uncw.edu/smithms/D-series.html
"""

import argparse
import csv
import re
from datetime import datetime
from pathlib import Path

ENTRY = re.compile(r"\[(D-\d+b?)\]\((\S+?)\)\.?\s*")
ART = re.compile(r"\]\((https://people\.uncw\.edu/\S+?\.(?:jpg|gif))\)", re.I)
CATEGORY = re.compile(r'### \[([^\]]+)\]\((\S+) "[^"]*"\)<br><br>\[!\[[^\]]*\]\((\S+?)\)\]\((\S+?)\)\s*<br><br>([^|]+?)\s*\|')
BASE = "https://people.uncw.edu/smithms/wD-series/wD-"
# checked 2026-12-24: the page's combined images are gone, separate a/b files exist
SPLIT = {BASE + n + ".jpg" for n in ("098", "128", "328")}
DEAD_ART = {BASE + "484o.jpg", BASE + "484_verso.jpg"}
ACE_COLUMNS = ["number", "author", "title", "cover_artist", "year", "listing",
               "original_title", "image_url", "original_art_urls", "source_url", "note"]
BORDER_COLUMNS = ["category", "description", "category_url", "thumbnail_url", "image_page_url"]


def plain(text):
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", re.sub(r"[*_#]", "", text)).strip()


def split_author(text):
    """Author words are upper case (or Mac..., l'...); the title starts after them."""
    words = text.split(" ")
    i, depth = 0, 0
    while i < len(words):
        word = words[i]
        following = words[i + 1] if i + 1 < len(words) else ""
        depth += word.count("(")
        upper = re.sub(r"^(Mac|Mc|l')", "", word).upper() == re.sub(r"^(Mac|Mc|l')", "", word)
        if not depth and word in ("A", "I") and re.search("[a-z]", following):
            break
        if not depth and not upper:
            break
        depth -= word.count(")")
        i += 1
    return " ".join(words[:i]), " ".join(words[i:])


def book(number, url, segment, source):
    segment = re.sub(r"\s+and$", "", plain(segment))
    author, rest = split_author(segment)
    title, _, details = rest.partition("(")
    artist = re.search(r"cover by ([^;)]+)", details)
    years = re.findall(r"(?<!c\. )(?<!c\.)\b(19\d\d)\b", details)
    listing = re.search(r'listed as (?:an? )?"([^"]+)', details)
    original = re.search(r"original title ?: ?([^;)]+)", details)
    note = "" if author and title and listing else "no edition listing given on the page"
    return [number, author, title.strip(), artist[1].strip() if artist else "",
            years[-1] if years else "", listing[1].strip() if listing else "",
            original[1].strip() if original else "", url, "", source, note]


def parse_ace(text, source):
    rows, excluded, last = [], [], []
    for line in (x.strip() for x in text.splitlines()):
        if not line or line == "---":
            continue
        if line.startswith("[D-"):
            marks = list(ENTRY.finditer(line))
            last = []
            for i, mark in enumerate(marks):
                segment = line[mark.end(): marks[i + 1].start() if i + 1 < len(marks) else None]
                parts = re.split(r"\) and (?=[A-Z])", segment)
                for n, part in enumerate(parts):
                    row = book(mark[1], mark[2], part + (")" if n + 1 < len(parts) else ""), source)
                    if len(parts) > 1 and mark[2] in SPLIT:
                        row[7] = mark[2].replace(".jpg", "ab"[n] + ".jpg")
                        row[10] = "the page's image link is dead; using the separate cover file"
                    elif len(parts) > 1:
                        row[10] = "the page gives one image link for both books"
                    if mark[1] == "D-144b" and mark[2].endswith("144a.jpg"):
                        row[7] = mark[2].replace("144a", "144b")
                        row[10] = "the page links the other book's cover; using the 144b file"
                    last.append(row)
            rows += last
            continue
        both = re.search(r"Cover art for both novels by ([^.]+)", plain(line))
        if both and last:
            for row in last:
                row[3] = row[3] or both[1].strip()
            continue
        links = [u for u in ART.findall(line) if u not in DEAD_ART]
        if links and last and "blueneonbar" not in line and "buttonhome" not in line:
            named = [r for r in last if r[2] and r[2].lower() in plain(line).lower()]
            for row in named or last:
                row[8] = " ".join(filter(None, [row[8], *links]))
        excluded.append((plain(line) or line, "editorial note or page furniture"))
    return rows, excluded


def parse_borders(text):
    rows = [[m[1], m[5].strip(), m[2], m[3], m[4]] for m in CATEGORY.finditer(text)]
    excluded = [(x.strip(), "page heading or introduction") for x in text.splitlines()
                if x.strip() and not x.startswith("|")]
    return rows, excluded


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--source", default="", help="web address of the ACE list page")
    args = ap.parse_args()

    started = datetime.now()
    done, dupes, errors, warnings, excluded = [], [], [], [], []
    ace, borders = [], []
    for name in args.files:
        try:
            text = Path(name).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:  # one bad file never stops the run
            errors.append((name, str(exc)))
            continue
        if "ACE Double" in text:
            rows, left = parse_ace(text, args.source)
            ace += rows
            done += [(f"{r[0]} {r[2]}", r[7]) for r in rows]
            warnings += [(f"{r[0]} {r[2]}", r[10]) for r in rows if r[10]]
        else:
            rows, left = parse_borders(text)
            borders += rows
            done += [(r[0], r[2]) for r in rows]
        excluded += [(t, why, Path(name).name) for t, why in left]
        if not rows:
            errors.append((name, "no entries found"))

    outputs = [("ace-westerns.csv", ACE_COLUMNS, ace), ("vignettes.csv", BORDER_COLUMNS, borders),
               ("left-out.csv", ["excluded_text", "reason", "file"], excluded)]
    for path, header, rows in outputs:
        with open(path, "w", newline="", encoding="utf-8") as fh:
            out = csv.writer(fh)
            out.writerow(header)
            out.writerows(rows)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {', '.join(args.files)}",
              f"Output      : {', '.join(str(Path(o[0]).resolve()) for o in outputs)}",
              "", "SUMMARY", f"  total: {len(done)}", f"  done this run: {len(done)}",
              "  already done (skipped): 0", f"  skipped on purpose: {len(dupes)}",
              f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("SKIPPED ON PURPOSE: repeated", dupes),
                         ("ERRORS", errors), ("WARNINGS", warnings)):
        report += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"{len(ace)} books, {len(borders)} categories, {len(excluded)} left out, "
          f"{len(warnings)} warnings, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
