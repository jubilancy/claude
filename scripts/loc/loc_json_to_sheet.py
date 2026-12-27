#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["openpyxl"]
# ///
"""
loc_json_to_sheet.py - JSON files from loc_json.py -> one spreadsheet with no doubles, plus a log.

What it does:
- Reads every .json in a folder of loc_json.py output, oldest first.
- Writes one .xlsx with three tabs:
    all-images  one row per item with a picture; an item found through several links
                has one row, and collected_from lists all of them
    exclusions  items with no picture online
    log         one row per link collected: date, link, items, how many were new
- Matches items by their Library of Congress number, so the same item from the
  older /pictures/ catalog and from the newer site counts once.
- --also marks items that are already in another CSV made from loc.gov.
- Writes results-log-{timestamp}.txt in the current folder on every run.

Usage:
    uv run scripts/loc/loc_json_to_sheet.py loc-json --output loc-covers.xlsx
    uv run scripts/loc/loc_json_to_sheet.py loc-json --output loc-covers.xlsx --also "Free to Use=free.csv"
"""

import argparse
import csv
import html
import json
import re
import sys
import urllib.parse as up
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

COLUMNS = ["item_id", "title", "creator", "date", "image_url", "thumbnail_url", "page_url", "genre", "subjects",
           "medium", "summary", "notes", "rights", "call_number", "reproduction_number", "collected_from", "also_in"]
LOG_COLUMNS = ["collected_on", "name", "link", "items_reported", "items_saved", "new_items", "already_had", "file",
               "description"]
MAX_CELL = 32_000  # .xlsx cell limit is 32,767


def text(v) -> str:
    if isinstance(v, (list, tuple)):
        return "; ".join(filter(None, (text(x) for x in v)))
    return "" if v is None else " ".join(html.unescape(str(v)).split())


def item_id(url: str) -> str:
    m = re.search(r"(?:/item/|//lccn\.loc\.gov/)([^/?#]+)", url or "")
    return m[1] if m else ""


def picture_key(url: str) -> str:
    """Digital id such as ppmsca.28156, from an image file or a /resource/ link."""
    m = re.search(r"/resource/([a-z]+\.[\w]+)", url or "")
    if m:
        return m[1].lower()
    m = re.search(r"/pnp/([a-z]+)/(?:[^/]+/)*(\w+?)(?:_\w+|[rtvu])?\.(?:jpg|gif|tif)", url or "")
    return f"{m[1]}.{m[2]}".lower() if m else ""


def row_new(r: dict) -> dict:
    """A result from the newer loc.gov JSON."""
    item = r.get("item") if isinstance(r.get("item"), dict) else {}

    def width(u: str) -> int:
        m = re.search(r"[#&]w=(\d+)", u)
        return int(m[1]) if m else 0

    images = sorted((u for u in r.get("image_url") or [] if "/storage-services/" in u or "image-services" in u),
                    key=width)
    clean = [u.split("#")[0] for u in images]
    creators = [c.get("title") for c in item.get("creators") or [] if isinstance(c, dict)]
    return {"item_id": item_id(r.get("id", "")) or item.get("id") or r.get("id", ""), "title": r.get("title"),
            "creator": creators or item.get("contributors") or r.get("contributor"),
            "date": item.get("created_published_date") or item.get("date") or r.get("date"),
            "image_url": clean[-1] if clean else "", "thumbnail_url": clean[0] if clean else "",
            "page_url": (r.get("id") or "").replace("http://", "https://"),
            "genre": item.get("genre"), "subjects": item.get("subjects") or r.get("subject"),
            "medium": item.get("medium"), "summary": item.get("summary"), "notes": item.get("notes"),
            "rights": item.get("rights_information") or item.get("rights_advisory"),
            "call_number": item.get("call_number"), "reproduction_number": item.get("reproduction_number")}


def row_old(r: dict) -> dict:
    """A result from the older /pictures/ catalog, which keeps genres among the subjects."""
    image = r.get("image") or {}
    real = {k: v for k, v in image.items() if isinstance(v, str) and "/storage-services/" in v}
    pk = str(r.get("pk") or "")
    return {"item_id": pk, "title": r.get("title"), "creator": r.get("creator"),
            "date": r.get("created_published_date"), "image_url": real.get("full") or real.get("thumb") or "",
            "thumbnail_url": real.get("thumb") or "", "page_url": f"https://www.loc.gov/item/{pk}/",
            "subjects": r.get("subjects"), "medium": r.get("medium"), "call_number": r.get("call_number"),
            "reproduction_number": r.get("reproduction_number")}


def link_name(data: dict) -> str:
    if data.get("title"):
        return text(data["title"])
    parts = up.urlsplit(data["source_link"])
    q = dict(up.parse_qsl(parts.query))
    if q.get("fi"):
        return f"{q.get('q', '').rstrip('.')} ({q['fi']})"
    m = re.match(r"/pictures/collection/([^/]+)", parts.path)
    if m:
        return f"Pictures collection: {m[1]}"
    return (" ".join(v for k, v in q.items() if k in ("q", "fa")) + f" ({parts.path.strip('/')})").strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="loc_json.py output -> one spreadsheet with no doubles")
    ap.add_argument("folder", type=Path)
    ap.add_argument("--output", type=Path, default=Path("loc-items.xlsx"))
    ap.add_argument("--also", action="append", default=[], metavar="NAME=CSV",
                    help="mark items already in this CSV (columns item_url, page_url, image_url are read)")
    ap.add_argument("--name", action="append", default=[], metavar="FILE=NAME", help="name to show for a JSON file")
    a = ap.parse_args()
    started = datetime.now()
    names = dict(x.split("=", 1) for x in a.name)
    done, errors, warnings, rows, log = [], [], [], {}, []

    loaded = []
    for path in sorted(a.folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            loaded.append((data["fetched"], path, data, data["results"]))
        except (ValueError, KeyError, TypeError) as e:
            errors.append((path.name, f"not a results file: {e!r}"))
    for fetched, path, data, results in sorted(loaded, key=lambda x: (x[0], x[1].name)):
        name = names.get(path.name) or link_name(data)
        new = 0
        for r in results:
            row = {k: text(v) for k, v in (row_old(r) if "pk" in r else row_new(r)).items()}
            have = rows.get(row["item_id"])
            if have is None:
                rows[row["item_id"]] = {**row, "collected_from": name}
                new += 1
                continue
            for k, v in row.items():  # fill gaps from the second copy
                if v and not have.get(k):
                    have[k] = v
            if name not in have["collected_from"].split(" | "):
                have["collected_from"] += f" | {name}"
        log.append([fetched[:10], name, data["source_link"], data.get("total_reported"), len(results), new,
                    len(results) - new, path.name, text(data.get("description"))])
        done.append((path.name, f"{len(results):,} items, {new:,} new"))

    for spec in a.also:
        label, file = spec.split("=", 1)
        ids, keys = set(), set()
        with open(file, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                for u in (r.get("item_url"), r.get("page_url"), r.get("image_url"), r.get("large_image_url")):
                    ids.add(item_id(u))
                    keys.add(picture_key(u))
        ids.discard("")
        keys.discard("")
        n = 0
        for row in rows.values():
            if row["item_id"] in ids or picture_key(row["image_url"]) in keys:
                row["also_in"] = label
                n += 1
        warnings.append((label, f"{n:,} of the collected items are in this file too (marked in also_in)"))

    with_image = [r for r in rows.values() if r["image_url"]]
    without = [r for r in rows.values() if not r["image_url"]]
    wb = Workbook(write_only=True)
    for title, head, body in (
            ("all-images", COLUMNS, [[r.get(c, "") for c in COLUMNS] for r in with_image]),
            ("exclusions", [*COLUMNS, "reason"], [[*(r.get(c, "") for c in COLUMNS), "no picture online"] for r in without]),
            ("log", LOG_COLUMNS, log)):
        ws = wb.create_sheet(title)
        ws.freeze_panes = "A2"
        for line in (head, *body):
            cells = []
            for v in line:
                if isinstance(v, str):
                    if len(v) > MAX_CELL:
                        warnings.append((str(line[0]), "a long text was cut to fit a cell"))
                    v = ILLEGAL_CHARACTERS_RE.sub("", v[:MAX_CELL])
                    v = "'" + v if v.startswith("=") else v  # never a formula
                cells.append(v)
            ws.append(cells)
    wb.save(a.output)

    finished = datetime.now()
    lists = {"SUCCESSFUL: READ": done, "ERRORS": errors, "WARNINGS": warnings}
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.0f}s)",
             f"Input       : {a.folder}", f"Output      : {a.output}", "", "SUMMARY",
             f"  Total files: {len(done) + len(errors)}", f"  Rows with a picture: {len(with_image)}",
             f"  Rows without a picture (exclusions): {len(without)}", "  Already done (skipped): 0"]
    lines += [f"  {k}: {len(v)}" for k, v in lists.items()]
    for k, v in lists.items():
        lines += ["", f"{k} ({len(v)})"]
        lines += [x for n, d in v for x in (f"  {n}", f"      {d}")] or ["  (none)"]
    out = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    n = 2
    while out.exists():
        out = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}-{n}.txt")
        n += 1
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"Log: {out}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
