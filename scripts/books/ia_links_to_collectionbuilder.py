# /// script
# requires-python = ">=3.11"
# ///
"""ia_links_to_collectionbuilder.py - turn a list of saved Internet Archive links into CollectionBuilder rows

Reads a Raindrop export (CSV, or the JSON of a Google Sheets range) with title, note, excerpt,
url, folder and cover columns. Keeps one row per archive.org item, leaves out the folders named
with --skip-folder, looks up each item's metadata, checks that its images load, and saves the
image to thumbs/ for review. Writes items.csv and a results-log-*.txt to the current folder.

Look through thumbs/ afterwards: some items show a blank page, a notice or a placeholder instead
of a cover. image_alt_text and genre are left empty to fill in by hand.

Usage:
    uv run scripts/books/ia_links_to_collectionbuilder.py bookmarks.csv
    uv run scripts/books/ia_links_to_collectionbuilder.py range.json --skip-folder "IA Collections" --tab ia_items
    uv run scripts/books/ia_links_to_collectionbuilder.py range.json --every-link --start 89
"""
import argparse, csv, html, json, pathlib, re, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

COLS = ["source_tab", "objectid", "title", "creator", "date", "description", "subject", "identifier",
        "language", "source", "type", "format", "rights", "rightsstatement", "display_template",
        "object_location", "image_small", "image_thumb", "image_alt_text", "genre", "publisher"]
GENERIC = "Internet Archive: Digital Library"
NOT_SUBJECTS = {"unsorted", "scrape", "yayyyy"}


def get(url, tries=3):
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "collectionbuilder-rows/1.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read(), r.headers.get_content_type()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429 or n == tries - 1:
                raise
        except OSError:
            if n == tries - 1:
                raise
        time.sleep(5 * (n + 1))


def text(value, sep="; "):
    if isinstance(value, list):
        value = sep.join(map(str, value))
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).split())


def shorten(value, limit=1500):
    return value if len(value) <= limit else value[:limit].rsplit(" ", 1)[0] + " ..."


def image_ok(url):
    try:
        data, kind = get(url)
        return data if kind.startswith("image/") and len(data) > 500 else None
    except OSError:
        return None


def load(path):
    raw = pathlib.Path(path).read_text(encoding="utf-8-sig")
    rows = json.loads(raw)["values"] if path.endswith(".json") else list(csv.reader(raw.splitlines(True)))
    head = rows[0]
    return [dict(zip(head, r + [""] * len(head))) for r in rows[1:] if any(r)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--skip-folder", action="append", default=[], help="leave out folders ending in this")
    ap.add_argument("--tab", default="ia_items", help="value for source_tab")
    ap.add_argument("--prefix", default="ia", help="objectid prefix")
    ap.add_argument("--start", type=int, default=1, help="first objectid number")
    ap.add_argument("--every-link", action="store_true", help="keep each link to the same item, such as an account's sub-pages")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    start = datetime.now()
    rows = load(args.input)
    skipped, errors, warnings, seen = [], [], [], {}
    for r in rows:
        m = re.search(r"archive\.org/details/([^/?#]+)", r["url"])
        folder = r["folder"].split(" / ")[-1]
        if not m:
            skipped.append((r["url"], "not an archive.org item link"))
        elif folder in args.skip_folder:
            skipped.append((r["url"], f"folder: {folder}"))
        elif (key := r["url"] if args.every_link else m[1]) in seen:
            skipped.append((r["url"], f"same item as {seen[key]}"))
        else:
            seen[key] = r["url"]
            r["id"], r["folder"] = m[1], folder
    pathlib.Path("thumbs").mkdir(exist_ok=True)
    keep = [r for r in rows if "id" in r]

    def convert(job):
        n, r = job
        ident = r["id"]
        try:
            meta = json.loads(get(f"https://archive.org/metadata/{ident}/metadata")[0]).get("result") or {}
        except Exception as e:
            meta = {}
            errors.append((ident, f"metadata did not load: {e}"))
        if not meta:
            warnings.append((ident, "no metadata; used the saved title and description"))
        saved = re.split(r" : (?:Free Download|Free Books|Free Texts)", r["title"])[0]
        account = ident.startswith("@")
        title = text(meta.get("title"), " ") or saved
        if account:
            title = ident[1:] if saved.startswith(GENERIC) else saved
        page = r["url"].split(ident, 1)[1].strip("/")
        if page:
            title += f" ({page})"
        desc = text(meta.get("description"), " ")
        if account or not desc:
            desc = r["excerpt"] or r["note"]
        creator = text(meta.get("creator"))
        creator = "" if creator == "None" else creator
        language = {"English": "eng", "Unknown": ""}.get(text(meta.get("language")), text(meta.get("language")))
        year = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", text(meta.get("date") or meta.get("year")))
        year = year[1] if year else ""
        subjects = [s.strip() for s in re.split(r";", text(meta.get("subject"))) if s.strip()]
        group = re.sub(r"^\d\d ", "", r["folder"])
        if group == "IA Collections":
            subjects.append("Internet Archive collections")
        if group.lower() not in NOT_SUBJECTS and not group.startswith(("Results for", "IA ")):
            subjects.append(group)
        base = f"https://archive.org/download/{ident}/page/cover"
        icon = f"https://archive.org/services/img/{ident}"
        data = image_ok(base + "_w800.jpg") if meta.get("mediatype") == "texts" else None
        if data:
            large, small, thumb = base + "_w1200.jpg", base + "_w800.jpg", base + "_w300.jpg"
            bad = [u for u in (large, thumb) if not image_ok(u)]
        else:
            large = small = thumb = icon
            if r["cover"] != icon and "rdl.ink" not in r["cover"] and (data := image_ok(r["cover"])):
                large = small = r["cover"]
            bad = [] if image_ok(icon) else [icon]
            data = data or image_ok(icon)
        for u in bad:
            errors.append((ident, f"image did not load: {u}"))
        old = meta.get("mediatype") == "texts" and year and int(year) <= 1930
        obj = f"{args.prefix}_{n:03}"
        if data:
            (pathlib.Path("thumbs") / f"{obj}.jpg").write_bytes(data)
        row = dict(zip(COLS, [
            args.tab, obj, title, creator, year, shorten(desc), "; ".join(dict.fromkeys(subjects)),
            ident, language, f"https://archive.org/details/{ident}" + (f"/{page}" if page else ""), "Image;StillImage", "image/jpeg",
            "Public domain in the United States (published before 1931)" if old else "Copyright not evaluated",
            "http://rightsstatements.org/vocab/NoC-US/1.0/" if old else "http://rightsstatements.org/vocab/CNE/1.0/",
            "image", large, small, thumb, "", "", text(meta.get("publisher"))]))
        print(obj, ident, meta.get("mediatype"), year, flush=True)
        return row

    with ThreadPoolExecutor(args.workers) as pool:
        done = list(pool.map(convert, enumerate(keep, args.start)))
    with open("items.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        w.writerows(done)
    end = datetime.now()
    log = f"results-log-{start:%Y-%m-%d_%H%M%S}.txt"

    def section(head, items):
        return [f"{head} ({len(items)})"] + ([f"{a}\n    {b}" for a, b in items] or ["(none)"]) + [""]

    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
             f"Input : {args.input}", "Output: items.csv, thumbs/", "",
             "SUMMARY", f"total: {len(rows)}", f"done this run: {len(done)}", "already done (skipped): 0",
             f"skipped on purpose: {len(skipped)}", f"errors: {len(errors)}", ""]
    lines += section("SUCCESSFUL: WRITTEN", [(d["identifier"], f"{d['objectid']} {d['title']}") for d in done])
    lines += section("SKIPPED ON PURPOSE: folder left out or repeated item", skipped)
    lines += section("ERRORS", errors) + section("WARNINGS", warnings)
    with open(log, "x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"{len(done)} written, {len(skipped)} left out, {len(errors)} errors\nLog: {log}")


if __name__ == "__main__":
    main()
