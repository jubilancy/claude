# /// script
# requires-python = ">=3.11"
# ///
"""commons_book_covers.py - public domain book covers from Wikimedia Commons to CollectionBuilder-CSV rows

Reads a Commons category (and its direct subcategories) and keeps images that Commons
marks "Public domain" and that carry a year of 1930 or earlier. Writes book-covers.csv
and left-out.csv, plus a results-log-*.txt, to the current folder.

Usage:
    uv run scripts/wikimedia/commons_book_covers.py
    uv run scripts/wikimedia/commons_book_covers.py "Category:Art Nouveau book covers" --max 60
"""
import argparse, csv, html, json, re, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime

API = "https://commons.wikimedia.org/w/api.php"
UA = "book-cover-fetch/1.0 (https://github.com/jubilancy/claude)"
COLS = ["objectid", "title", "creator", "date", "description", "subject", "source", "identifier",
        "type", "format", "rights", "rightsstatement", "display_template", "object_location",
        "image_small", "image_thumb", "image_alt_text"]


def api(**params):
    url = API + "?" + urllib.parse.urlencode({**params, "format": "json", "formatversion": 2})
    for attempt in range(7):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 6:
                raise
            time.sleep(30 * (attempt + 1))


def clean(value):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())


def members(category, kind):
    res = api(action="query", list="categorymembers", cmtitle=category, cmtype=kind, cmlimit=500)
    time.sleep(8)
    return [m["title"] for m in res["query"]["categorymembers"]]


def info(titles, width):
    res = api(action="query", titles="|".join(titles), prop="imageinfo",
              iiprop="url|mime|extmetadata", iiurlwidth=width)
    time.sleep(8)
    return {p["title"]: p["imageinfo"][0] for p in res["query"]["pages"] if p.get("imageinfo")}


def write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("category", nargs="?", default="Category:Art Nouveau book covers")
    ap.add_argument("--max", type=int, default=60)
    args = ap.parse_args()
    start = datetime.now()
    done, left, errors = [], [], []
    try:
        files = members(args.category, "file")
        for sub in members(args.category, "subcat"):
            files += members(sub, "file")
    except Exception as e:
        files = []
        errors.append((args.category, str(e)))
    files = list(dict.fromkeys(files))
    for i in range(0, len(files), 20):
        batch = files[i:i + 20]
        if len(done) >= args.max:
            left += [(t, "over the --max limit") for t in files[i:]]
            break
        try:
            big, small = info(batch, 960), info(batch, 330)
        except Exception as e:
            errors += [(t, str(e)) for t in batch]
            continue
        for title in batch:
            x = big.get(title)
            if not x or title not in small:
                errors.append((title, "no image information"))
                continue
            m = {k: clean(str(v.get("value", ""))) for k, v in x.get("extmetadata", {}).items()}
            year = re.search(r"\b(1[4-9]\d\d|20\d\d)\b", m.get("DateTimeOriginal", ""))
            if x["mime"] not in ("image/jpeg", "image/png"):
                left.append((title, "not a JPEG or PNG: " + x["mime"]))
            elif m.get("LicenseShortName") != "Public domain":
                left.append((title, "license: " + (m.get("LicenseShortName") or "none")))
            elif not year or int(year.group()) > 1930:
                left.append((title, "date: " + (m.get("DateTimeOriginal") or "none")))
            elif len(done) >= args.max:
                left.append((title, "over the --max limit"))
            else:
                name = re.sub(r"^File:|\.\w+$", "", title).replace("_", " ")
                done.append([f"cover_{len(done) + 1:03}", name, m.get("Artist", ""), year.group(),
                             m.get("ImageDescription", ""), "book covers; Art Nouveau",
                             x["descriptionurl"], title, "Image;StillImage", x["mime"], "Public domain",
                             m.get("LicenseUrl", ""), "image", x["url"], x["thumburl"],
                             small[title]["thumburl"], ""])
    write("book-covers.csv", COLS, done)
    write("left-out.csv", ["file", "reason"], left + errors)
    end = datetime.now()
    log = f"results-log-{start:%Y-%m-%d_%H%M%S}.txt"

    def section(head, items):
        return [f"{head} ({len(items)})"] + ([f"{a}\n    {b}" for a, b in items] or ["(none)"]) + [""]

    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
             f"Input : {args.category}", "Output: book-covers.csv, left-out.csv", "",
             "SUMMARY", f"total: {len(files)}", f"done this run: {len(done)}",
             "already done (skipped): 0", f"skipped on purpose: {len(left)}", f"errors: {len(errors)}", ""]
    lines += section("SUCCESSFUL: WRITTEN", [(r[7], r[0]) for r in done])
    for why in ("not a JPEG", "license", "date", "over the"):
        lines += section(f"SKIPPED ON PURPOSE: {why}", [x for x in left if x[1].startswith(why)])
    lines += section("ERRORS", errors) + section("WARNINGS", [])
    with open(log, "x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"{len(done)} written, {len(left)} left out, {len(errors)} errors\nLog: {log}")


if __name__ == "__main__":
    main()
