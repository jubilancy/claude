#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "requests",
# ]
# ///
"""
met_to_sheet_csv.py - Public domain works by one artist or maker at The Met -> CSV with the columns of the "all-images" Google Sheet tab.

What it does:
- Reads the Met's open access dataset (MetObjects.csv, about 340 MB). Downloads it if the file isn't there.
- Keeps the rows whose artist column contains the name you give and that are marked public domain.
- Looks up each object in the Met's API to get its image links. No key needed.
- Writes one row per object, in dataset order. image_url is the full-size image. second_image_url holds any
  further images of the same object, separated by " | ".
- section is the series named in the title, such as "Birds of the Tropics series (N38)". Blank if the title names none.
- One request at a time, with waits and retries when the Met refuses one. API answers are kept in
  met-api-cache.jsonl, so a second run only asks for what is missing.
- Objects without an image are left out of the CSV and listed in the log.
- Objects that are not public domain go to met-exclusions_<timestamp>.csv, with the columns of the "exclusions" tab.
- Every run writes a NEW met-sheet_<timestamp>.csv, met-exclusions_<timestamp>.csv and results-log-<timestamp>.txt in the current folder.

Usage:
    uv run scripts/met/met_to_sheet_csv.py "George S. Harris"
    uv run scripts/met/met_to_sheet_csv.py "George S. Harris" --source-page "https://www.metmuseum.org/art/collection/search?..."
    uv run scripts/met/met_to_sheet_csv.py "George S. Harris" --dataset path/to/MetObjects.csv --limit 10
"""

import argparse
import csv
import json
import re
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import requests

DATASET_URL = "https://media.githubusercontent.com/media/metmuseum/openaccess/master/MetObjects.csv"
API = "https://collectionapi.metmuseum.org/public/collection/v1/objects/{}"
CACHE = Path("met-api-cache.jsonl")
COLUMNS = ["source_file", "file_name", "collection", "title", "description", "creator", "image_url", "link", "source_page",
           "kind", "section", "group", "item_id", "number", "page", "plate", "plate_title", "image_title", "year", "date",
           "uploaded_by", "details", "likes", "keywords", "image_text", "shop", "price", "price_before", "sold_out", "sizes",
           "large_image_url", "second_image_url", "matched_by"]
EXCLUSION_COLUMNS = ["from_tab", "source_file", "kind", "section", "title", "text", "link", "reason", "number"]
SERIES = re.compile(r".*\bfrom (?:the )?(?:series )?(.+?\s*\(N\d+[^)]*\)|.+?\bseries(?: \d+)?)", re.I)


def fetch(session, object_id, delay):
    """The API's answer for one object. Raises after the last try."""
    reason = ""
    for attempt in range(6):
        time.sleep(delay if not attempt else min(60, 3 * 2 ** attempt))
        try:
            r = session.get(API.format(object_id), timeout=40)
            if r.status_code == 200 and "json" in r.headers.get("content-type", ""):
                return r.json()
            reason = f"HTTP {r.status_code}, {r.headers.get('content-type', 'no type')}"
            if r.status_code == 404:
                break
        except (requests.RequestException, ValueError) as e:
            reason = f"{type(e).__name__}: {e}"
    raise RuntimeError(reason)


def series_of(title):
    m = SERIES.search(title)
    return " ".join(m.group(1).split()) if m else ""


def write_exclusions(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, EXCLUSION_COLUMNS, restval="")
        w.writeheader()
        for row in rows:
            w.writerow({"from_tab": "all-images", "source_file": "MetObjects.csv (The Met open access dataset)", "kind": row["Medium"].lower(),
                        "section": series_of(row["Title"]), "title": row["Title"],
                        "link": f"https://www.metmuseum.org/art/collection/search/{row['Object ID']}",
                        "reason": "not public domain at The Met", "number": row["Object Number"]})


def makers(row):
    names = [n.strip() for n in row["Artist Display Name"].split("|")]
    roles = [r.strip() for r in row["Artist Role"].split("|")]
    if len(names) != len(roles):
        roles = [""] * len(names)
    return [(n, r) for n, r in zip(names, roles) if n]


def to_row(row, obj, source_page):
    who = makers(row)
    return {
        "source_file": "MetObjects.csv (The Met open access dataset)",
        "file_name": urllib.parse.unquote(obj["primaryImage"].rsplit("/", 1)[-1]),
        "collection": f"The Met: {row['Credit Line'].split(',')[0]}" if row["Credit Line"] else "The Met",
        "title": row["Title"],
        "creator": "; ".join(f"{n} ({r.lower()})" if r else n for n, r in who),
        "image_url": obj["primaryImage"],
        "link": f"https://www.metmuseum.org/art/collection/search/{row['Object ID']}",
        "source_page": source_page,
        "kind": row["Medium"].lower(),
        "section": series_of(row["Title"]),
        "group": "; ".join(n for n, r in who if "publisher" in r.lower()),
        "item_id": row["Object ID"],
        "number": row["Object Number"],
        "year": row["Object Date"],
        "details": ". ".join(x for x in (row["Dimensions"], row["Credit Line"], row["Department"], "Public domain") if x),
        "keywords": ", ".join(t for t in row["Tags"].split("|") if t),
        "second_image_url": " | ".join(obj.get("additionalImages") or []),
    }


def block(title, items):
    lines = [f"{title} ({len(items)})", "-" * 60]
    for item, detail in items:
        lines += [f"  {item}", f"      {detail}"]
    return "\n".join(lines + ([] if items else ["  (none)"])) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("artist", help="text to find in the artist column, e.g. \"George S. Harris\"")
    p.add_argument("--dataset", type=Path, default=Path("MetObjects.csv"))
    p.add_argument("--source-page", default="https://github.com/metmuseum/openaccess", help="value for the source_page column")
    p.add_argument("--delay", type=float, default=0.3, help="seconds between requests")
    p.add_argument("--limit", type=int, default=0, help="only the first N public domain objects")
    a = p.parse_args()

    start = datetime.now()
    stamp = start.strftime("%Y-%m-%d_%H%M%S")
    out, log = Path(f"met-sheet_{stamp}.csv"), Path(f"results-log-{stamp}.txt")
    left_out = Path(f"met-exclusions_{stamp}.csv")
    done, cached, no_image, restricted, errors, warnings = [], [], [], [], [], []
    total = 0
    try:
        session = requests.Session()
        if not a.dataset.exists():
            part = a.dataset.with_name(a.dataset.name + ".part")
            with session.get(DATASET_URL, stream=True, timeout=60) as r, part.open("wb") as f:
                r.raise_for_status()
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            part.rename(a.dataset)
        with a.dataset.open(encoding="utf-8-sig", newline="") as f:
            found = [r for r in csv.DictReader(f) if a.artist.lower() in r["Artist Display Name"].lower()]
        total = len(found)
        public = [r for r in found if r["Is Public Domain"] == "True"]
        restricted = [(r["Object ID"], r["Title"]) for r in found if r["Is Public Domain"] != "True"]
        write_exclusions(left_out, [r for r in found if r["Is Public Domain"] != "True"])
        if a.limit:
            public = public[:a.limit]
        cache = {}
        if CACHE.exists():
            for line in CACHE.read_text(encoding="utf-8").splitlines():
                try:
                    obj = json.loads(line)
                    cache[str(obj["objectID"])] = obj
                except (ValueError, KeyError):
                    warnings.append((CACHE.name, "a damaged line was ignored"))
        with out.open("w", encoding="utf-8", newline="") as f, CACHE.open("a", encoding="utf-8") as keep:
            w = csv.DictWriter(f, COLUMNS, restval="")
            w.writeheader()
            for i, row in enumerate(public, 1):
                oid = row["Object ID"]
                try:
                    obj, known = cache.get(oid), oid in cache
                    if not known:
                        obj = fetch(session, oid, a.delay)
                        keep.write(json.dumps(obj, ensure_ascii=False) + "\n")
                        keep.flush()
                    if not obj.get("isPublicDomain"):
                        warnings.append((oid, "the API does not mark it public domain"))
                    if obj.get("title") != row["Title"]:
                        warnings.append((oid, f"title differs in the API: {obj.get('title')}"))
                    if not obj.get("primaryImage"):
                        no_image.append((oid, row["Title"]))
                        continue
                    w.writerow(to_row(row, obj, a.source_page))
                    (cached if known else done).append((oid, row["Title"]))
                except Exception as e:
                    errors.append((oid, str(e)))
                if i % 50 == 0:
                    print(f"{i}/{len(public)}  errors: {len(errors)}", flush=True)
    except Exception as e:
        errors.append((str(a.dataset), f"{type(e).__name__}: {e}"))
    finally:
        end = datetime.now()
        log.write_text("\n".join([
            f"Run started : {start:%Y-%m-%d %H:%M:%S}",
            f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({str(end - start).split('.')[0]})",
            f"Input       : {a.dataset}, artist contains \"{a.artist}\"",
            f"Output      : {out}, {left_out}",
            "", "SUMMARY", "-" * 60,
            f"  Total found for this artist   : {total}",
            f"  Written, looked up this run   : {len(done)}",
            f"  Written, from earlier lookups : {len(cached)}",
            f"  Skipped, not public domain    : {len(restricted)}",
            f"  Skipped, no image             : {len(no_image)}",
            f"  Errors                        : {len(errors)}",
            f"  Warnings                      : {len(warnings)}", "",
            block("SUCCESSFUL: WRITTEN", done),
            block("SUCCESSFUL: WRITTEN FROM EARLIER LOOKUPS", cached),
            block("SKIPPED ON PURPOSE: NOT PUBLIC DOMAIN", restricted),
            block("SKIPPED ON PURPOSE: NO IMAGE", no_image),
            block("ERRORS", errors),
            block("WARNINGS", warnings)]), encoding="utf-8")
        print(f"{len(done) + len(cached)} rows: {out}\nLog: {log}")


if __name__ == "__main__":
    main()
