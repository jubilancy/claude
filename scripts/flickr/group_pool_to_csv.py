# /// script
# requires-python = ">=3.10"
# dependencies = ["gallery-dl"]
# ///
"""group_pool_to_csv.py - every photo in the pool of one Flickr group, one CSV row per photo

Uses Flickr's website API through gallery-dl, so no API key is needed and no image is downloaded.
Flickr lists only the newest 10,000 photos of a pool and 4,000 per search, so bigger pools are read
four ways and joined by photo id: the newest pages of the pool, a search of the group split by
upload date, the pool's photos for each of its most used tags, and then the pool of each member found
so far. The log compares the result with Flickr's own count. Older photos can still be missed when
their owner hides from Flickr search and used none of those tags.

Photo ids in --known files (one id per line, or any text holding flickr.com/photos/... or
staticflickr.com links) are left out as repeats. Answers are kept in the --cache folder, so a
stopped run carries on where it was; delete the folder for a fresh read. Every run writes
results-log-{timestamp}.txt in the current folder. Needs account_albums_to_csv.py beside it.

Usage:
    uv run scripts/flickr/group_pool_to_csv.py https://www.flickr.com/groups/NAME/ -o pool.csv
    uv run scripts/flickr/group_pool_to_csv.py 49652971@N00 -o new.csv --known old-links.txt
"""

import argparse
import csv
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from gallery_dl import extractor
from gallery_dl.extractor.flickr import FlickrAPI

from account_albums_to_csv import EXTRAS, SIZES, find_year, known_ids, strip_tags, text

EXTRAS += ",date_added"
POOL_LIMIT, SEARCH_LIMIT = 10000, 4000
COLUMNS = ["title", "creator", "group", "image_url", "link", "year", "description", "tags", "rights",
           "date_taken", "date_uploaded", "date_added_to_group", "width", "height", "original_width",
           "original_height", "largest_image_url", "thumbnail_url", "file_name", "photo_id",
           "creator_id", "creator_url", "group_url", "group_description"]
local = threading.local()


def api():
    if not hasattr(local, "api"):
        ex = extractor.find("https://www.flickr.com/photos/flickr/")
        ex.initialize()
        local.api = FlickrAPI(ex)
    return local.api


def day(stamp):
    return datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m-%d") if stamp else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("group", help="group address or id")
    ap.add_argument("-o", "--out", default="pool.csv")
    ap.add_argument("--known", nargs="*", default=[], help="files holding links or ids already collected")
    ap.add_argument("--cache", default="flickr-group-cache")
    ap.add_argument("--delay", type=float, default=0.5, help="seconds each worker waits after a request")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--tags", type=int, default=40, help="how many of the most used tags to read")
    args = ap.parse_args()

    started = datetime.now()
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    gid = args.group
    if "/" in gid:
        gid = api()._call("urls.lookupGroup", {"url": gid})["group"]["id"]
    info = api()._call("groups.getInfo", {"group_id": gid})["group"]
    name, about = text(info["name"]), strip_tags(info["description"])
    group_url = f"https://www.flickr.com/groups/{info.get('path_alias') or gid}/"
    licenses = {str(x["id"]): x["name"]
                for x in api()._call("photos.licenses.getInfo", {})["licenses"]["license"]}
    known = known_ids(args.known)
    photos, read, cached, errors, warnings = {}, [], [], [], []

    def fetch(job):
        """One page of one listing: (label, method, params) -> Flickr's 'photos' answer or None."""
        label, method, params = job
        file = cache / (re.sub(r"\W+", "_", f"{gid} {label}") + ".json")
        if file.exists():
            cached.append((label, "from the cache"))
            return json.loads(file.read_text())
        try:
            data = api()._call(method, {"group_id": gid, "per_page": 500, "extras": EXTRAS, **params})["photos"]
        except Exception as exc:  # one bad page never stops the run
            errors.append((label, f"{type(exc).__name__}: {exc}"))
            return None
        file.write_text(json.dumps(data))
        read.append((label, f"{len(data['photo'])} photos"))
        time.sleep(args.delay)
        return data

    def keep(answers):
        for data in answers:
            for p in (data or {}).get("photo", []):
                old = photos.get(p["id"], {})
                photos[p["id"]] = {**old, **{k: v for k, v in p.items() if v not in (None, "")}}

    def read_all(pool, listings, limit):
        """Read page 1 of every listing, then the other pages. Returns {label: total}."""
        first = list(pool.map(fetch, [(f"{l} page 1", m, {**p, "page": 1}) for l, m, p in listings]))
        keep(first)
        rest, totals = [], {}
        for (label, method, params), data in zip(listings, first):
            if data:
                totals[label] = int(data["total"])
                if totals[label] > limit:
                    warnings.append((label, f"{totals[label]} photos, only the first {limit} can be read"))
                last = min(int(data["pages"]), limit // 500)
                rest += [(f"{label} page {n}", method, {**params, "page": n}) for n in range(2, last + 1)]
        keep(pool.map(fetch, rest))
        return totals

    with ThreadPoolExecutor(args.workers) as pool:
        total = read_all(pool, [("pool", "groups.pools.getPhotos", {})], POOL_LIMIT).get("pool", 0)
        print(f"{name}: Flickr counts {total}; newest pages gave {len(photos)}")
        if total > POOL_LIMIT:
            years = [(f"search {y}-{h}", "photos.search",
                      {"safe_search": 3, "min_upload_date": f"{y}-{a}", "max_upload_date": f"{y}-{b}"})
                     for y in range(2004, started.year + 1)
                     for h, a, b in (("first half", "01-01 00:00:00", "06-30 23:59:59"),
                                     ("second half", "07-01 00:00:00", "12-31 23:59:59"))]
            read_all(pool, years, SEARCH_LIMIT)
            print(f"with the search: {len(photos)}")
            tags = Counter(t for p in photos.values() for t in (p.get("tags") or "").split())
            read_all(pool, [(f"tag {t}", "groups.pools.getPhotos", {"tags": t})
                            for t, _ in tags.most_common(args.tags)], POOL_LIMIT)
            print(f"with the {args.tags} most used tags: {len(photos)}")
            done = set()
            while owners := sorted({p["owner"] for p in photos.values()} - done):
                read_all(pool, [(f"member {o}", "groups.pools.getPhotos", {"user_id": o}) for o in owners],
                         POOL_LIMIT)
                done |= set(owners)
            print(f"with each of {len(done)} members: {len(photos)}")
    if len(photos) < total:
        warnings.append((group_url, f"Flickr's count is {total}, {len(photos)} photos were found"))

    rows, repeats, videos = [], [], []
    for pid, p in photos.items():
        creator_url = f"https://www.flickr.com/photos/{p.get('pathalias') or p['owner']}/"
        link = f"{creator_url}{pid}/"
        if pid in known:
            repeats.append((link, text(p.get("title"))))
            continue
        if p.get("media") == "video":
            videos.append((link, text(p.get("title"))))
            continue
        size = next((s for s in SIZES if p.get(f"url_{s}")), "")
        big = next((s for s in "okh" + SIZES if p.get(f"url_{s}")), "")
        image = p.get(f"url_{size}", "")
        if not image:
            warnings.append((link, "no image link"))
        desc = strip_tags(p.get("description"))
        rows.append({
            "title": text(p.get("title")), "creator": text(p.get("ownername")), "group": name,
            "image_url": image, "link": link, "year": find_year(text(p.get("title")), desc),
            "description": desc, "tags": ", ".join((p.get("tags") or "").split()),
            "rights": licenses.get(str(p.get("license")), ""), "date_taken": p.get("datetaken", ""),
            "date_uploaded": day(p.get("dateupload")), "date_added_to_group": day(p.get("dateadded")),
            "width": p.get(f"width_{size}", ""), "height": p.get(f"height_{size}", ""),
            "original_width": p.get("o_width", ""), "original_height": p.get("o_height", ""),
            "largest_image_url": p.get(f"url_{big}", ""), "thumbnail_url": p.get("url_q", ""),
            "file_name": image.split("?")[0].rsplit("/", 1)[-1], "photo_id": pid,
            "creator_id": p["owner"], "creator_url": creator_url, "group_url": group_url,
            "group_description": about,
        })
    rows.sort(key=lambda r: (r["date_added_to_group"], r["photo_id"]), reverse=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).seconds} s)",
             f"Input : {group_url}; known: {', '.join(args.known) or '(none)'}", f"Output: {args.out}", "",
             "SUMMARY", f"  Photos by Flickr's count: {total}", f"  Different photos found: {len(photos)}",
             f"  Rows written: {len(rows)}", f"  Pages read this run: {len(read)}",
             f"  Pages already in the cache: {len(cached)}",
             f"  Skipped on purpose: {len(repeats) + len(videos)}", f"  Errors: {len(errors)}"]
    for head, items in (("SUCCESSFUL: PAGES READ", read), ("SUCCESSFUL: SKIPPED, ALREADY IN CACHE", cached),
                        ("SKIPPED ON PURPOSE: PHOTO ALREADY COLLECTED", repeats),
                        ("SKIPPED ON PURPOSE: VIDEO", videos), ("ERRORS", errors), ("WARNINGS", warnings)):
        lines += ["", f"{head} ({len(items)})"]
        lines += [x for a, b in items for x in (a, f"    {b}")] or ["(none)"]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[5:13]))
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
