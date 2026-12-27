#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["openpyxl"]
# ///
"""
free_to_use_to_image_db.py - Free to Use CSV -> .xlsx rows for the image database sheet.

What it does:
- Reads the CSV made by free_to_use_to_csv.py and writes an .xlsx whose columns
  are those of the "image database (all 10 sheets)" Google Sheet, plus nine new
  ones at the end (medium, place, rights and so on).
- The set name goes in two filter columns: collection and source_tab.
- Gaps in the Library of Congress details say n/a. century and year stay blank
  when no year is known. image_type, century and year are read from the words
  in the title and details, so they are partly guesses.
- With --older, a text file of item links already in the database (one per
  line), rows for the same items get a line in the note column.
- Upload the .xlsx, copy its tab into the database, and paste the values under
  the last row.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/loc/free_to_use_to_image_db.py free-to-use.csv out.xlsx --first-row-id 55432
    uv run scripts/loc/free_to_use_to_image_db.py free-to-use.csv out.xlsx --first-row-id 55432 --older links.txt
"""

import argparse
import collections
import csv
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

import openpyxl

SHEET_COLUMNS = """row_id source_sheet source_tab source_row row_type image_type collection site file_type copies
century year title creator image_url link credit category genre tags description alt_text file_name book page date
note item_id book_author creator_url collection_url tag_url manifest_url scan timestamp md5 file_size wiki_project
format format_url dimensions courtesy item_count all_time_views avg_rating reviews list_number story source_file
source_page excluded reason original_title original_creator original_image original_link original_collection
other""".split()
NEW_COLUMNS = ["medium", "place", "rights", "source_collection", "call_number", "item_title", "item_url",
               "large_image_url", "collection_description"]
SAME_NAME = ["title", "creator", "image_url", "alt_text", "genre", "date", "medium", "place", "rights",
             "call_number", "item_title", "item_url", "large_image_url"]
# First match wins. The names are the ones the database already uses, plus Photo.
TYPES = [("Stereoscopic photo", r"stereograph|stereoscop"),
         ("Video", r"motion picture film|film, video"),
         ("Postcard", r"post ?card"),
         ("Poster", r"\bposters?\b"),
         ("Map", r"\bmaps?\b|\batlas\b"),
         ("Photo", r"photo|negative|transparenc|daguerreotype|ambrotype|tintype|cartes? de visite|glass plate|albumen|photochrom"),
         ("Manuscript art", r"manuscript|book of hours"),
         ("Print", r"lithograph|engraving|etching|woodcut|chromolith|\bprints?--|\bprint\b"),
         ("Artwork", r"drawing|watercolor|painting"),
         ("Book cover", r"\bcover\b"),
         ("Book illustration", r"illustrat|\bbook\b")]


def image_type(row):
    for source in (("genre", "medium"), ("title",), ("original_format", "item_title", "alt_text")):
        text = " ".join(row[c] for c in source).lower()
        for name, pattern in TYPES:
            if re.search(pattern, text):
                return name
    return "Mixed or not known"


def find_year(row):
    for text in (row["date"], row["title"], row["item_title"]):
        if m := re.search(r"(?<![\w#$.,-])(?:c|ca\.? ?|©)?(1[4-9]\d\d|20[0-2]\d)(?:s\b|(?!\w|,\d))", text):
            return int(m[1])
    return None


def century(year):
    n = (year - 1) // 100 + 1
    return f"{n}{'st' if n == 21 else 'th'} century"


def convert(row, row_id, source_row, older):
    get = {k: "" if v == "n/a" else v for k, v in row.items()}
    out = {c: row[c] for c in SAME_NAME}
    name = unquote(urlparse(row["image_url"]).path.rsplit("/", 1)[-1])
    out.update(row_id=row_id, source_sheet="Library of Congress Free to Use", source_tab=row["type"],
               source_row=source_row, row_type="Image", image_type=image_type(get), collection=row["type"],
               site="Library of Congress", file_type=name.rsplit(".", 1)[-1].lower().replace("jpeg", "jpg"),
               link=row["page_url"], credit="Library of Congress", category=row["original_format"],
               tags=row["subjects"], file_name=name, collection_url=row["set_url"],
               source_collection=row["collection"], collection_description=row["set_description"])
    item = re.search(r"/item/([^/]+)", get["item_url"])
    out["item_id"] = item[1] if item else "n/a"
    if year := find_year(get):
        out.update(year=year, century=century(year))
    if item and item[1] in older:
        out["note"] = "Same item as an older row from the Loc.gov JSON API sheet, which has no title"
    return out


def section(title, items):
    body = [f"{a}\n    {b}" for a, b in items] or ["(none)"]
    return "\n".join([f"{title} ({len(items)})", "-" * 60, *body]) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", type=Path)
    ap.add_argument("xlsx", type=Path)
    ap.add_argument("--first-row-id", type=int, required=True)
    ap.add_argument("--older", type=Path)
    args = ap.parse_args()
    started, rows, done, errors = datetime.now(), [], [], []
    older = set(re.findall(r"/item/([^/\s]+)", args.older.read_text(encoding="utf-8"))) if args.older else set()
    with args.csv.open(encoding="utf-8-sig", newline="") as f:
        for n, row in enumerate(csv.DictReader(f), 2):
            try:
                rows.append(convert(row, args.first_row_id + len(rows), n, older))
                done.append((row["page_url"], f"{row['type']}: {row['title'][:80]}"))
            except Exception as e:
                errors.append((f"line {n}", repr(e)))
    counts, seen = collections.Counter(r["image_url"] for r in rows), set()
    for r in rows:
        url = r["image_url"]
        r["copies"] = "Only copy" if counts[url] == 1 else "Repeat" if url in seen else "First copy"
        seen.add(url)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "loc-free-to-use"
    columns = SHEET_COLUMNS + NEW_COLUMNS
    for i, r in enumerate([dict(zip(columns, columns)), *rows], 1):
        for j, c in enumerate(columns, 1):
            if r.get(c) not in (None, ""):
                cell = ws.cell(i, j, r[c])
                if isinstance(r[c], str):
                    cell.data_type = "s"  # a title that starts with = is text
    wb.save(args.xlsx)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    with log.open("x", encoding="utf-8") as f:
        f.write(f"Run started : {started:%Y-%m-%d %H:%M:%S}\nRun finished: {finished:%Y-%m-%d %H:%M:%S} "
                f"({finished - started})\nInput       : {args.csv}\nOutput      : {args.xlsx}\n\nSUMMARY\n{'-' * 60}\n"
                f"Total               : {len(done) + len(errors)}\nDone this run       : {len(done)}\n"
                f"Already done        : 0\nSkipped on purpose  : 0\nErrors              : {len(errors)}\n"
                f"Also in older rows  : {sum('note' in r for r in rows)}\n\n")
        f.write("\n".join([section("SUCCESSFUL: WRITTEN", done),
                           section("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", []), section("ERRORS", errors)]))
    print(f"{len(rows)} rows -> {args.xlsx}\nErrors: {len(errors)}\nLog: {log}")
    for c in ("image_type", "century", "copies", "file_type"):
        print(c, dict(collections.Counter(r.get(c, "") for r in rows).most_common()))
    print("Also in older rows:", sum("note" in r for r in rows))


if __name__ == "__main__":
    main()
