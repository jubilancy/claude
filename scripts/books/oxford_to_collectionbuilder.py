# /// script
# requires-python = ">=3.10"
# dependencies = ["openpyxl"]
# ///
"""oxford_to_collectionbuilder.py - merge an Oxford World's Classics book list into a CollectionBuilder sheet.

Matches the two by ISBN. Books missing from the CollectionBuilder tab become new
rows; books already there get the extra details (subtitle, ISBN, format, date,
price, Oxford link and cover). It never edits the inputs: it writes a new .xlsx
with two tabs, ready to copy into the Google Sheet:

  details   one line per existing all-items row, holding only the extra columns
  new_rows  the missing books, with every column

Usage:
    uv run scripts/books/oxford_to_collectionbuilder.py all-items.xlsx oxford.xlsx merge.xlsx
    uv run scripts/books/oxford_to_collectionbuilder.py all-items.xlsx oxford.xlsx merge.xlsx --check-covers

    # after pasting, confirm that every book and detail arrived
    uv run scripts/books/oxford_to_collectionbuilder.py merged-all-items.xlsx oxford.xlsx --verify

Each run writes results-log-{YYYY-MM-DD_HHMMSS}.txt to the current folder.
"""

import argparse
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook

EXTRA = ["subtitle", "isbn", "book_format", "publication_date", "price", "oup_link", "oup_cover"]
SOURCE_TAB = "oxford_worlds_classics"


def rows_of(path, tab=None):
    book = load_workbook(path, data_only=True)
    sheet = book[tab] if tab else book.worksheets[0]
    return [list(r) for r in sheet.iter_rows(values_only=True)]


def text(value):
    return "" if value is None else str(value)


def oxford_books(path):
    rows = rows_of(path)
    books = []
    for row in rows[1:]:
        if not any(row):
            continue
        b = dict(zip(rows[0], row))
        b["isbn"] = str(int(b["isbn"]))
        b["day"] = b["date"].strftime("%Y-%m-%d")
        books.append(b)
    return books


def extras(b):
    return [text(b["subtitle"]), b["isbn"], b["format"], b["day"], b["price"], b["link"], b["cover"]]


def row_isbn(row):
    """ISBN of an Oxford row that is already in all-items, read from its cover link."""
    if not text(row[1]).startswith("owc_"):
        return None
    m = re.search(r"97801\d{8}", " ".join(text(c) for c in row))
    return m[0] if m else None


def cover_status(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            kind = r.headers.get("Content-Type", "")
            return "" if kind.startswith("image/") else f"not an image: {kind}"
    except Exception as e:
        return str(e)


def write_log(start, inputs, output, groups):
    path = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    n = 1
    while path.exists():
        n += 1
        path = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}-{n}.txt")
    end = datetime.now()
    out = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
           f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).total_seconds():.0f}s)",
           f"Input       : {inputs}", f"Output      : {output}", "", "SUMMARY"]
    out += [f"  {name}: {len(items)}" for name, items in groups]
    for name, items in groups:
        out += ["", f"{name} ({len(items)})"]
        out += [f"{a}\n    {b}" for a, b in items] or ["(none)"]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out[5:6 + len(groups)]))
    print(f"Log: {path}")


def verify(items, books):
    head, by_isbn = items[0], {}
    ix = {name: i for i, name in enumerate(head)}
    for r in items[1:]:
        if text(r[1]).startswith("owc_"):
            by_isbn.setdefault(text(r[ix["isbn"]]), []).append(r)
    good, bad = [], []
    for b in books:
        found = by_isbn.get(b["isbn"], [])
        label = f"{b['isbn']} {b['title']}"
        if len(found) != 1:
            bad.append((label, f"{len(found)} rows with this ISBN"))
            continue
        r = found[0]
        diff = [f"{k}: {r[ix[k]]!r} is not {v!r}" for k, v in zip(EXTRA, extras(b))
                if (text(r[ix[k]]) != text(v) if k != "price" else r[ix[k]] != v)]
        if r[ix["source_tab"]] == SOURCE_TAB:
            diff += [f"{k}: {r[ix[k]]!r} is not {v!r}" for k, v in
                     (("title", b["title"]), ("creator", b["author"])) if text(r[ix[k]]) != text(v)]
        (bad if diff else good).append((label, "; ".join(diff) or text(r[1])))
    ids = [r[1] for r in items[1:]]
    bad += [(text(i), "objectid used more than once") for i in {i for i in ids if ids.count(i) > 1}]
    return good, bad


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("items")
    p.add_argument("oxford")
    p.add_argument("output", nargs="?")
    p.add_argument("--check-covers", action="store_true", help="open the cover link of every new book")
    p.add_argument("--verify", action="store_true", help="compare a merged all-items tab with the Oxford list")
    a = p.parse_args()
    if not a.verify and not a.output:
        p.error("give an output .xlsx, or use --verify")
    start = datetime.now()
    items, books = rows_of(a.items, "all-items"), oxford_books(a.oxford)

    if a.verify:
        good, bad = verify(items, books)
        write_log(start, f"{a.items}, {a.oxford}", "(verify only)",
                  [("SUCCESSFUL: BOOK AND DETAILS MATCH", good), ("ERRORS", bad)])
        sys.exit(1 if bad else 0)

    head = [h for h in items[0] if h and h not in EXTRA]
    wanted = {b["isbn"]: b for b in books}
    updated, only_here, have, errors = [], [], set(), []
    details = [["objectid", *EXTRA]]
    for r in items[1:]:
        isbn = row_isbn(r)
        line = [r[1]] + [None] * len(EXTRA)
        if isbn:
            have.add(isbn)
            if isbn in wanted:
                line = [r[1], *extras(wanted[isbn])]
                updated.append((f"{r[1]} {r[2]}", isbn))
            else:
                line[2] = isbn
                only_here.append((f"{r[1]} {r[2]}", f"{isbn} is not in the Oxford list; only its ISBN is filled in"))
        details.append(line)

    last = max((int(r[1][4:]) for r in items[1:] if re.fullmatch(r"owc_\d+", text(r[1]))), default=0)
    new_rows, added = [[*head, *EXTRA]], []
    for b in books:
        if b["isbn"] in have:
            continue
        last += 1
        base = {"source_tab": SOURCE_TAB, "objectid": f"owc_{last}", "title": b["title"], "creator": b["author"],
                "date": b["date"].year, "subject": "Oxford World\u2019s Classics", "language": "eng",
                "source": b["link"], "image_small": b["cover"], "image_thumb": b["cover"],
                "publisher": "Oxford University Press"}
        new_rows.append([base.get(h) for h in head] + extras(b))
        added.append((f"owc_{last} {b['title']}", b["isbn"]))

    if a.check_covers:
        urls = [r[head.index("image_small")] for r in new_rows[1:]]
        with ThreadPoolExecutor(8) as pool:
            for (name, _), url, why in zip(added, urls, pool.map(cover_status, urls)):
                if why:
                    errors.append((name, f"cover did not open: {why} {url}"))

    book = Workbook()
    for i, (name, data) in enumerate((("details", details), ("new_rows", new_rows))):
        ws = book.active if i == 0 else book.create_sheet()
        ws.title = name
        for r, line in enumerate(data, 1):
            for c, value in enumerate(line, 1):
                if value not in (None, ""):
                    cell = ws.cell(r, c, value)
                    if isinstance(value, str):
                        cell.data_type, cell.number_format = "s", "@"
    book.save(a.output)
    write_log(start, f"{a.items}, {a.oxford}", a.output,
              [("SUCCESSFUL: NEW ROWS", added), ("SUCCESSFUL: DETAILS ADDED TO EXISTING ROWS", updated),
               ("SKIPPED ON PURPOSE: NOT IN THE OXFORD LIST", only_here), ("ERRORS", errors)])


if __name__ == "__main__":
    main()
