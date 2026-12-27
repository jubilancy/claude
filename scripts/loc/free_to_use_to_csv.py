#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# ///
"""
free_to_use_to_csv.py - Library of Congress Free to Use sets -> one CSV with a type column.

What it does:
- Reads the list of sets from https://www.loc.gov/free-to-use/?fo=json, then
  every set page, so sets newer than the official dataset are included.
- Downloads the official dataset (https://data.labs.loc.gov/free-to-use/) and
  adds creator, date, subjects, rights and so on to pictures it recognises.
  Pictures are matched on the file id in the link, so nothing is guessed;
  unmatched pictures keep their row with n/a in those columns. Very long cells
  (some rights notes) are cut at 2,000 characters.
- Writes one row per picture per set. "type" is the set's title. A picture in
  two sets has two rows.
- Waits 5 seconds between loc.gov requests (the Crawl-Delay in its robots.txt).
  Pages are kept in the cache folder, so a rerun only fetches what is missing.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/loc/free_to_use_to_csv.py                        # every set -> ./loc-free-to-use.csv
    uv run scripts/loc/free_to_use_to_csv.py --only cats,dogs       # some sets
    uv run scripts/loc/free_to_use_to_csv.py --urls urls.txt        # only the set URLs in a file
    uv run scripts/loc/free_to_use_to_csv.py --cache loc-cache --output out.csv
"""

import argparse
import csv
import html
import json
import re
import time
import urllib.request as ur
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

BASE = "https://www.loc.gov"
INDEX = BASE + "/free-to-use/?fo=json"
DATASET = "https://data.labs.loc.gov/free-to-use/metadata.json"
DELAY = 5.0
MAX_CELL = 2000  # some rights notes run past 70,000 characters; Google Sheets stops at 50,000
RETRIES = 4
COLUMNS = ["type", "title", "alt_text", "image_url", "page_url", "creator", "date", "genre",
           "subjects", "medium", "original_format", "place", "rights", "collection", "call_number",
           "item_title", "item_url", "large_image_url", "set_url", "set_description",
           "details_from_dataset"]


def fetch_json(url, path):
    """Return the JSON at url, from the cache when there is a good copy."""
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    error = None
    for attempt in range(RETRIES):
        try:
            req = ur.Request(url, headers={"User-Agent": "loc-free-to-use/1.0"})
            with ur.urlopen(req, timeout=90) as r:
                text = r.read().decode("utf-8")
            data = json.loads(text)
            path.write_text(text, encoding="utf-8")
            return data
        except Exception as e:  # network, HTTP or bad JSON: wait and retry
            error = e
            time.sleep(DELAY * (attempt + 1))
        finally:
            time.sleep(DELAY)
    raise RuntimeError(f"{url}: {error}")


def clean(text):
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def join(value):
    if not isinstance(value, list):
        value = [value] if value else []
    text = "; ".join(dict.fromkeys(clean(v) for v in value if v))
    return text if len(text) <= MAX_CELL else text[:MAX_CELL - 3].rstrip() + "..."


def walk(pages):
    for p in pages:
        yield p
        yield from walk(p.get("children") or [])


def strip_name(name):
    """A storage file name without its extension and size suffix (3c21044v.jpg -> 3c21044)."""
    name = re.sub(r"\.(?:jpg|gif|png|tif)$", "", name)
    return re.sub(r"(?<=\d)(?:_150px|[rtvq])$", "", name)


def file_keys(url):
    """Ids that name one item: item number, resource id, or pairs of storage folders.

    /resource/cph.3c21044/ is stored under .../cph/.../3c21044v.jpg, and
    /resource/rbc0001.2003juv0001/ under ...:rbc0001:2003:2003juv0001:0001.
    """
    path = urlparse(url or "").path.lower()
    keys = set()
    if m := re.search(r"/item/([^/]+)", path):
        keys.add("item:" + m[1])
        keys.add("file:" + m[1])
    if m := re.search(r"/resource/([^/]+)", path):
        keys.add("file:" + m[1])
        keys.add("file:" + re.sub(r"\.0$", "", m[1]))
    if m := re.search(r"/resource/hhh\.([^/.]+)\.photos", path):  # building surveys
        keys.add("file:habshaer." + m[1])
    if m := re.search(r"service[:/](.+?)(?:/full/.*)?$", path):
        parts = re.split(r"[:/]", m[1])
        last = strip_name(parts[-1])
        # some ids end in a letter themselves (bbc.0068f is stored as 0068fr.jpg)
        names = parts + [last, re.sub(r"(?:_150px|[rtvq])$", "", last)]
        keys.update(f"file:{x}.{y}" for i, x in enumerate(names) for y in names[i + 1:])
    return keys


def index_dataset(records):
    index = {}
    for rec in records:
        urls = [rec.get("Id"), rec.get("Url"), *(rec.get("Preview_url") or [])]
        for key in set().union(*(file_keys(u) for u in urls)):
            index.setdefault(key, []).append(rec)
    return index


def find_record(index, link):
    for key in sorted(file_keys(link)):
        found = {r["Id"]: r for r in index.get(key, [])}
        if len(found) == 1:  # more than one item: do not guess
            return next(iter(found.values()))
    return None


def large_image(previews, link):
    """The biggest preview, only when its file is the very picture linked (not a book's cover)."""
    m = re.search(r"/resource/[^/.]+\.([^/]+)", urlparse(link).path.lower())
    best, best_width = "", 399
    for u in previews:
        path = urlparse(u).path.lower().split("/full/")[0]
        width = re.search(r"[#&]w=(\d+)", u)
        if m and width and int(width[1]) > best_width and strip_name(re.split(r"[:/]", path)[-1]) == m[1]:
            best, best_width = u.split("#")[0], int(width[1])
    return best


def make_row(page, item, rec):
    link = (item.get("link") or "").strip()
    row = dict.fromkeys(COLUMNS, "")
    row.update(type=clean(page["title"]), title=clean(item.get("title")), alt_text=clean(item.get("alt")),
               image_url=urljoin(BASE, item.get("image") or "") if item.get("image") else "",
               page_url=urljoin(BASE, link) if link else "", set_url=page["url"],
               set_description=clean(" ".join(page.get("description") or [])).split(" Browse more content")[0],
               details_from_dataset="yes" if rec else "no")
    if rec:
        row.update(creator=join([c.get("Name") for c in rec["Creators"] or rec["Contributors"] or []]),
                   date=join(rec["Date_text"] or rec["Date"]), genre=join(rec["Genre"]),
                   subjects=join(rec["Subject_headings"] or rec["Subjects"]), medium=join(rec["Medium"]),
                   original_format=join(rec["Original_format"]), place=join(rec["Location_text"]),
                   rights=join(rec["Rights"]), collection=join(rec["Source_collection"]),
                   call_number=join(rec["Call_number"]), item_title=join(rec["Title"]),
                   item_url=rec["Url"] or rec["Id"], large_image_url=large_image(rec["Preview_url"] or [], link))
    return row


def section(title, items):
    lines = [f"{title} ({len(items)})", "-" * 60]
    for name, detail in items:
        lines += [str(name), f"    {detail}"]
    return "\n".join(lines + ([] if items else ["(none)"])) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated set names from the URL, such as cats,dogs")
    ap.add_argument("--urls", type=Path, help="text file of free-to-use URLs, one per line")
    ap.add_argument("--cache", type=Path, default=Path("loc-cache"))
    ap.add_argument("--output", type=Path, default=Path("loc-free-to-use.csv"))
    args = ap.parse_args()
    started = datetime.now()
    args.cache.mkdir(parents=True, exist_ok=True)
    done, skipped, errors, warnings, rows = [], [], [], [], []

    try:
        pages = [p for p in walk(fetch_json(INDEX, args.cache / "_index.json")["pages"]) if p.get("slug")]
        wanted = None
        if args.only:
            wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        if args.urls:
            found = re.findall(r"/free-to-use/([a-z0-9-]+)/?", args.urls.read_text(encoding="utf-8"))
            wanted = (wanted or set()) | set(found)
        if wanted is not None:
            known = {p["slug"] for p in pages}
            errors += [(s, "not a set on loc.gov/free-to-use") for s in sorted(wanted - known)]
            skipped = [(p["url"], "not in the list given") for p in pages if p["slug"] not in wanted]
            pages = [p for p in pages if p["slug"] in wanted]
        try:
            index = index_dataset(fetch_json(DATASET, args.cache / "_dataset.json"))
        except Exception as e:
            index = {}
            warnings.append((DATASET, f"no details added: {e}"))
        for page in pages:
            try:
                data = fetch_json(f"{BASE}/free-to-use/{page['slug']}/?fo=json", args.cache / f"{page['slug']}.json")
                items = [i for c in data["content"]["components"]
                         for g in c.get("masonry_gallery") or [] for i in g["items"]]
                if not items:
                    raise RuntimeError("no pictures on the page")
                new = [make_row(page, i, find_record(index, i.get("link"))) for i in items]
                rows += new
                matched = sum(r["details_from_dataset"] == "yes" for r in new)
                done.append((page["url"], f"{len(new)} pictures, {matched} with dataset details"))
                warnings += [(f"{page['slug']}: {r['title'][:80]}", "no link to a page on loc.gov")
                             for r in new if not r["page_url"]]
            except Exception as e:
                errors.append((page["url"], str(e)))
    except Exception as e:
        errors.append((INDEX, str(e)))

    with args.output.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows({k: v or "n/a" for k, v in r.items()} for r in rows)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    with log.open("x", encoding="utf-8") as f:
        f.write(f"Run started : {started:%Y-%m-%d %H:%M:%S}\n"
                f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})\n"
                f"Input       : {INDEX}\nOutput      : {args.output}\n\n"
                f"SUMMARY\n{'-' * 60}\nTotal sets          : {len(done) + len(skipped) + len(errors)}\n"
                f"Done this run       : {len(done)}\nAlready done        : 0\n"
                f"Skipped on purpose  : {len(skipped)}\nErrors              : {len(errors)}\n"
                f"Rows written        : {len(rows)}\n"
                f"Rows with details   : {sum(r['details_from_dataset'] == 'yes' for r in rows)}\n\n")
        f.write("\n".join([section("SUCCESSFUL: WRITTEN", done),
                           section("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", []),
                           section("SKIPPED ON PURPOSE: NOT IN THE LIST GIVEN", skipped),
                           section("ERRORS", errors), section("WARNINGS", warnings)]))
    print(f"{len(rows)} rows from {len(done)} sets -> {args.output}\nErrors: {len(errors)}\nLog: {log}")


if __name__ == "__main__":
    main()
