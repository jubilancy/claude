# /// script
# requires-python = ">=3.10"
# dependencies = ["gallery-dl"]
# ///
"""account_albums_to_csv.py - every photo in every album of one Flickr account, one CSV row per photo

Uses Flickr's website API through gallery-dl, so no API key is needed and no image is downloaded.
Each album takes one request (500 photos each). A photo that is in several albums gets one row that
lists them all. Photos in no album are left out. Photo ids listed in --known files (one id per
line, or any text holding flickr.com/photos/... or staticflickr.com links) are left out as repeats.

Album answers are kept in the --cache folder, so a stopped run carries on where it was. Every run
writes results-log-{timestamp}.txt in the current folder.

Usage:
    uv run scripts/flickr/account_albums_to_csv.py 26518458@N05 -o photos.csv
    uv run scripts/flickr/account_albums_to_csv.py 26518458@N05 -o new.csv --known old-links.txt
    uv run scripts/flickr/account_albums_to_csv.py 26518458@N05 -o photos.csv --cache cache/
"""

import argparse
import csv
import html
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from gallery_dl import extractor
from gallery_dl.extractor.flickr import FlickrAPI

EXTRAS = ("description,license,date_upload,date_taken,owner_name,path_alias,tags,media,o_dims,"
          "url_o,url_k,url_h,url_l,url_c,url_z,url_m,url_n,url_s,url_q")
SIZES = "lczmns"  # largest size up to 1024 px that Flickr really has
COLUMNS = ["title", "creator", "albums", "image_url", "link", "tags", "description", "year",
           "rights", "date_taken", "date_uploaded", "width", "height", "original_width",
           "original_height", "largest_image_url", "thumbnail_url", "file_name", "photo_id",
           "album_urls", "album_descriptions", "creator_url"]


def text(value):
    value = value.get("_content", "") if isinstance(value, dict) else value
    return html.unescape(str(value or "")).strip()


def strip_tags(value):
    """'<a href="URL">words</a>' -> 'words (URL)'; other tags are removed."""
    def link(m):
        url, words = html.unescape(m[1]), re.sub(r"<[^>]+>", "", m[2]).strip()
        return words if words and words in url else f"{words} ({url})"
    value = str((value or {}).get("_content", "") if isinstance(value, dict) else value or "")
    value = re.sub(r'<a\s[^>]*?href="([^"]*)"[^>]*>(.*?)</a>', link, value, flags=re.S)
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", value)).strip()


YEAR = r"(?<!\d)(1[89]\d\d|20[0-2]\d)(?!\d)"


def find_year(title, desc):
    """Year of the edition shown: '(1961)' in the title, then 'this reprint / first edition ...
    published in 1961', then any other year. ISBNs and bare book numbers such as '1951' are not years."""
    found = [y for group in re.findall(r"\(([^)]*)\)", title) for y in re.findall(YEAR, group)]
    if not found:
        found = re.findall(r"(?:this|edition|reprint|impression|reissue)[^.\n]{0,60}?published[^.\n\d]{0,40}?"
                           r"(?:\d{1,2}(?:st|nd|rd|th)?\s+\w+\s+)?" + YEAR, desc, re.I)
    if found:
        return found[-1]
    found = (re.findall(r"published[^\n]{0,60}?" + YEAR, desc, re.I)
             or re.findall(YEAR, re.sub(r"S?BN[^\n]*|\b0[ .]14[ .\d]*", "", desc)))
    return found[0] if found else ""


def known_ids(paths):
    ids = set()
    for path in paths:
        body = Path(path).read_text(encoding="utf-8", errors="replace")
        ids |= set(re.findall(r"flickr\.com/photos/[^/\s\"]+/(\d{6,})", body))
        ids |= set(re.findall(r"staticflickr\.com/(?:\d+/)+(\d{6,})_", body))
        ids |= set(re.findall(r"^\s*(\d{6,})\s*$", body, re.M))
    return ids


def pages(api, method, params, key, item):
    out, page = [], 1
    while True:
        data = api._call(method, {**params, "per_page": 500, "page": page})[key]
        out += data[item]
        if page >= int(data["pages"]):
            return out
        page += 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("account", help="account id such as 26518458@N05")
    ap.add_argument("-o", "--out", default="photos.csv")
    ap.add_argument("--known", nargs="*", default=[], help="files holding links or ids already collected")
    ap.add_argument("--cache", default="flickr-cache")
    ap.add_argument("--delay", type=float, default=1.0)
    args = ap.parse_args()

    started = datetime.now()
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    ex = extractor.find(f"https://www.flickr.com/photos/{args.account}/")
    ex.initialize()
    api = FlickrAPI(ex)
    licenses = {str(x["id"]): x["name"] for x in api._call("photos.licenses.getInfo", {})["licenses"]["license"]}
    albums = pages(api, "photosets.getList", {"user_id": args.account}, "photosets", "photoset")
    known = known_ids(args.known)
    print(f"{len(albums)} albums, {len(known)} photo ids already collected")

    written, cached, errors, warnings, repeats, videos, photos = [], [], [], [], [], [], {}
    for n, album in enumerate(albums, 1):
        url = f"https://www.flickr.com/photos/{args.account}/albums/{album['id']}"
        name, file = text(album["title"]), cache / f"{album['id']}.json"
        try:
            if file.exists():
                got = json.loads(file.read_text())
                cached.append((url, name))
            else:
                got = pages(api, "photosets.getPhotos", {"photoset_id": album["id"], "user_id": args.account,
                                                         "extras": EXTRAS}, "photoset", "photo")
                file.write_text(json.dumps(got))
                written.append((url, f"{name}: {len(got)} photos"))
                time.sleep(args.delay)
        except Exception as exc:  # one bad album never stops the run
            errors.append((url, f"{name}: {type(exc).__name__}: {exc}"))
            continue
        want = int(album["photos"]) + int(album.get("videos") or 0)
        if len(got) != want:
            warnings.append((url, f"{name}: Flickr's count is {want}, the album listing gave {len(got)}"))
        for p in got:
            photos.setdefault(p["id"], (p, []))[1].append((name, url, strip_tags(album["description"])))
        print(f"[{n}/{len(albums)}] {name}: {len(got)}")

    rows = []
    for pid, (p, sets) in photos.items():
        link = f"https://www.flickr.com/photos/{p.get('pathalias') or args.account}/{pid}/"
        if pid in known:
            repeats.append((link, text(p["title"])))
            continue
        if p.get("media") == "video":
            videos.append((link, text(p["title"])))
            continue
        size = next((s for s in SIZES if p.get(f"url_{s}")), "")
        big = next((s for s in "okh" + SIZES if p.get(f"url_{s}")), "")
        image = p.get(f"url_{size}", "")
        if not image:
            warnings.append((link, "no image link"))
        desc = strip_tags(p.get("description"))
        rows.append({
            "title": text(p["title"]), "creator": text(p.get("ownername")),
            "albums": " | ".join(s[0] for s in sets), "image_url": image, "link": link,
            "tags": ", ".join((p.get("tags") or "").split()), "description": desc,
            "year": find_year(text(p["title"]), desc),
            "rights": licenses.get(str(p.get("license")), ""), "date_taken": p.get("datetaken", ""),
            "date_uploaded": datetime.fromtimestamp(int(p["dateupload"]), timezone.utc).strftime("%Y-%m-%d"),
            "width": p.get(f"width_{size}", ""), "height": p.get(f"height_{size}", ""),
            "original_width": p.get("o_width", ""), "original_height": p.get("o_height", ""),
            "largest_image_url": p.get(f"url_{big}", ""), "thumbnail_url": p.get("url_q", ""),
            "file_name": image.split("?")[0].rsplit("/", 1)[-1], "photo_id": pid,
            "album_urls": " | ".join(s[1] for s in sets),
            "album_descriptions": "\n\n".join(f"{s[0]}: {s[2]}" for s in sets if s[2]),
            "creator_url": f"https://www.flickr.com/photos/{p.get('pathalias') or args.account}/",
        })
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)

    finished = datetime.now()
    entries = sum(len(s) for _, s in photos.values())
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).seconds} s)",
             f"Input : {args.account}; known: {', '.join(args.known) or '(none)'}", f"Output: {args.out}", "",
             "SUMMARY", f"  Albums: {len(albums)}", f"  Albums read this run: {len(written)}",
             f"  Albums already in the cache: {len(cached)}", f"  Album entries: {entries}",
             f"  Different photos: {len(photos)}", f"  Rows written: {len(rows)}",
             f"  Skipped on purpose: {len(repeats) + len(videos)}", f"  Errors: {len(errors)}"]
    for head, items in (("SUCCESSFUL: ALBUMS READ", written), ("SUCCESSFUL: SKIPPED, ALREADY IN CACHE", cached),
                        ("SKIPPED ON PURPOSE: PHOTO ALREADY COLLECTED", repeats),
                        ("SKIPPED ON PURPOSE: VIDEO", videos), ("ERRORS", errors), ("WARNINGS", warnings)):
        lines += ["", f"{head} ({len(items)})"]
        lines += [x for a, b in items for x in (a, f"    {b}")] or ["(none)"]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[5:14]))
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
