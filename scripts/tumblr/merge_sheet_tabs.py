#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["openpyxl"]
# ///
"""
merge_sheet_tabs.py - turn a many-tab image sheet into two tabs: all-images and exclusions.

What it does:
- Reads the sheet downloaded as .xlsx. It needs an "all images" tab plus the per-kind tabs
  made from the CSVs of clippings_to_csv.py and source_headers_to_csv.py.
- extra.csv: one row per "all images" row, in the same order, with the details only the
  other tabs have (price, page, year, shop...). Paste it to the right of "all images".
- exclusions.csv: everything that is not an image row, with a from_tab column. Leaves out
  images and links that are already in "all images", and repeated links or text.
- A second product image gets the details of its product.
- Makes no network requests and does not change the .xlsx.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/tumblr/merge_sheet_tabs.py sheet.xlsx
    uv run scripts/tumblr/merge_sheet_tabs.py sheet.xlsx --out csv
"""

import argparse
import csv
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import openpyxl

DETAILS = ("kind section group item_id number page plate plate_title image_title year date uploaded_by "
           "details likes keywords image_text shop price price_before sold_out sizes large_image_url "
           "second_image_url matched_by").split()
EXCLUSIONS = ("from_tab source_file kind section title text link reason number page author illustrator "
              "translator other_people release_date language original_publication isbn credits images").split()
URL = r"https?://\S+"


def shown(cell):
    """The cell as the sheet shows it, so $143 stays $143."""
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).upper()
    if isinstance(value, datetime):
        if "h" in cell.number_format:
            return value.strftime("%Y-%m-%d %H:%M:%S")
        return value.strftime("%Y-%m-%d" if cell.number_format.startswith("yyyy") else "%b %d, %Y")
    if isinstance(value, (int, float)):
        text = str(int(value)) if value == int(value) else str(value)
        return "$" + text if "$" in cell.number_format else text
    return str(value)


def read_tabs(path):
    tabs = {}
    for sheet in openpyxl.load_workbook(path):
        rows = [[shown(c) for c in row] for row in sheet.iter_rows()]
        head = [x for x in rows[0] if x] if rows else []
        tabs[sheet.title] = [dict(zip(head, row)) for row in rows[1:] if any(row)]
    return tabs


def add_details(images, tabs, problems):
    """Details for each image row, and the rows of the other tabs that have no image."""
    details, no_image = [{} for _ in images], []
    places = defaultdict(list)
    for n, row in enumerate(images):
        places[row["source_file"], row["image_url"]].append(n)
    for tab, rows in tabs.items():
        if not rows or "image_url" not in rows[0]:
            continue
        taken = defaultdict(int)
        for row in rows:
            if not row["image_url"]:
                no_image.append((tab, row))
                continue
            key = row["source_file"], row["image_url"]
            if taken[key] >= len(places[key]):
                problems.append((row["image_url"], f"in {tab} but not in all images"))
                continue
            found = {c: row[c] for c in DETAILS if row.get(c)}
            if found.get("section") == images[places[key][taken[key]]].get("collection"):
                del found["section"]
            details[places[key][taken[key]]] = found
            taken[key] += 1
            for n in places.get((row["source_file"], row.get("second_image_url")), []):
                if not details[n]:
                    details[n] = {c: v for c, v in found.items() if c != "second_image_url"}
                    break
    return details, no_image


def exclusion_rows(tabs, no_image):
    def item(tab, row, **fields):
        return {"from_tab": tab, "source_file": row.get("source_file") or row.get("file", ""), **fields}

    for tab, r in no_image:
        if tab == "book illustrations":
            yield item(tab, r, kind="illustration without image", section=r["book"], title=r["illustration"],
                       link=r["place_in_book"] or r["book_page"], reason=r["matched_by"], number=r["number"],
                       page=r["page"], author=r["author"])
        else:
            text = [r.get(c) for c in ("details", "description", "keywords", "source_page")]
            yield item(tab, r, kind=r.get("kind", ""), section=r.get("section", ""), title=r.get("title", ""),
                       text="\n".join(filter(None, text)), link=r.get("link", ""), reason="no image in the source")
    for r in tabs.get("books", []):
        more = {c: r[c] for c in EXCLUSIONS if c in r and c != "source_file"}
        yield item("books", r, kind="book", title=r["book"], link=r["book_page"],
                   reason="book details, not an image", **more)
    for tab in ("gutenberg links", "bodleian links"):
        for r in tabs.get(tab, []):
            yield item(tab, r, kind=r["kind"], section=r.get("list", ""), title=r.get("book", ""),
                       link=r["link"], reason="link, not an image")
    for r in tabs.get("source info", []):
        is_link = re.fullmatch(URL, r["value"])
        yield item("source info", r, kind=r["field"], reason="top of the source file",
                   **{"link" if is_link else "text": r["value"]})
    for r in tabs.get("left out", []):
        found = re.fullmatch(rf"(.*?)\s*({URL})", r["content"], re.S)
        if found and not re.search(URL, found[1]) and not r["reason"].startswith("text"):
            yield item("left out", r, text=found[1], link=found[2], reason=r["reason"])
        else:
            yield item("left out", r, text=r["content"], reason=r["reason"])


def without_repeats(rows, images, repeats):
    known = {r.get(c) for r in images for c in ("image_url", "link", "source_page")} - {""}
    links, texts = set(), set()
    for row in rows:
        link, text = row.get("link", ""), (row["source_file"], row.get("text"))
        if row["from_tab"] in ("gutenberg links", "bodleian links", "left out"):
            why = ("image already in all images" if row["reason"].startswith("repeat")
                   else "link already in all images" if link in known
                   else "repeated link" if link in links
                   else "repeated text" if not link and text in texts else "")
            if why:
                repeats.append((link or row["text"], f"{why} ({row['from_tab']}, {row['source_file']})"))
                continue
            if not link:
                texts.add(text)
        if link:
            links.add(link)
        yield row


def write_csv(path, columns, rows):
    # Drive drops one apostrophe at the start of a cell, so write two.
    with open(path, "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(columns)
        out.writerows([re.sub(r"^'", "''", row.get(c, "")) for c in columns] for row in rows)


def write_log(started, source, outputs, done, repeats, problems, total):
    finished = datetime.now()
    path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.1f}s)",
             f"Input       : {source}", f"Output      : {', '.join(map(str, outputs)) or '(none)'}", "",
             "SUMMARY", f"  Total rows read   : {total}", f"  Done this run     : {sum(n for _, n in done)}",
             "  Already done      : 0", f"  Skipped on purpose: {len(repeats)}", f"  Errors            : {len(problems)}"]
    lists = (("SUCCESSFUL: WRITTEN", [(name, f"{n} rows") for name, n in done]),
             ("SKIPPED ON PURPOSE: REPEATS", repeats), ("ERRORS", problems))
    for title, items in lists:
        lines += ["", f"{title} ({len(items)})"]
        lines += [x for name, why in items for x in (f"  {name}", f"      {why}")] or ["  (none)"]
    with open(path, "x", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("sheet", type=Path, help="the sheet downloaded as .xlsx")
    parser.add_argument("--out", type=Path, default=Path("."), help="folder for the two CSVs")
    args = parser.parse_args()
    started = datetime.now()
    outputs, done, repeats, problems, total = [], [], [], [], 0
    try:
        tabs = read_tabs(args.sheet)
        total = sum(map(len, tabs.values()))
        images = tabs.pop("all images")
        details, no_image = add_details(images, tabs, problems)
        kept = list(without_repeats(exclusion_rows(tabs, no_image), images, repeats))
        args.out.mkdir(parents=True, exist_ok=True)
        for name, columns, rows in (("extra.csv", DETAILS, details), ("exclusions.csv", EXCLUSIONS, kept)):
            write_csv(args.out / name, columns, rows)
            outputs.append(args.out / name)
            done.append((name, len(rows)))
    except Exception as error:
        problems.append((str(args.sheet), f"{type(error).__name__}: {error}"))
    log = write_log(started, args.sheet, outputs, done, repeats, problems, total)
    print(f"{', '.join(f'{name}: {n} rows' for name, n in done) or 'nothing written'}; "
          f"{len(repeats)} repeats left out, {len(problems)} errors")
    print(f"Log: {log}")


if __name__ == "__main__":
    main()
