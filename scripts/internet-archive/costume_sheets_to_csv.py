# /// script
# requires-python = ">=3.11"
# ///
"""costume_sheets_to_csv.py - the 125 color sheets of "Zur Geschichte der Kostüme" (Internet Archive) as one CSV row per sheet

Joins the titles read from each printed sheet (zurgeschichteder00brau-sheets.txt) to the
volume's own English table of contents (zurgeschichteder00brau-contents.txt) by the
number printed on the sheet, adds upright full-size image links for both halves of
each sheet, and checks that every link opens as an image. Writes a
results-log-*.txt to the current folder.

Usage:
    uv run scripts/internet-archive/costume_sheets_to_csv.py
    uv run scripts/internet-archive/costume_sheets_to_csv.py --output sheets.csv --no-check
"""
import argparse, csv, json, pathlib, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

ITEM = "zurgeschichteder00brau"
HERE = pathlib.Path(__file__).parent
FIRST_PAGE = 27  # viewer page of sheet 1; each sheet is 2 image pages + 2 blank pages
COLS = ["sheet", "title", "title_german", "period", "places_and_peoples", "contents_english", "notes",
        "artist", "image_top", "image_bottom", "page_top", "page_bottom", "bilderbogen_number", "tags",
        "book_title", "book_creator", "publisher", "contributor", "source_url"]
BAAR = 'The typed contents mistranslate "Baar", a region in Baden, as "Stanza Singer".'
NOTES = {
    "1198": BAAR, "1204": BAAR,
    "1137": 'The typed contents have "Silesia-Holstein" and "Probst"; the sheet prints Schleswig-Holstein and Probsteierin (a woman of the Probstei).',
    "990": 'The typed contents give "1802-1912" in one entry; its other entries say 1802-1812.',
    "1034": "The typed contents list this as sheet 70; the sheet itself is number 80.",
    "786": "The typed contents list this as sheet 46; the sheet itself is number 47.",
    "661": "The typed contents list this as sheet 38 in one entry; the sheet itself is number 36.",
    "566": "The typed contents list this as sheet 23; the sheet itself is number 27.",
}


def read(name):
    lines = (HERE / f"{ITEM}-{name}.txt").read_text(encoding="utf-8").splitlines()
    return [line.split("|") for line in lines if line and not line.startswith("#")]


def image(page):  # viewer page n27 is scan file 0028; the scans lie sideways, so turn them upright
    return (f"https://iiif.archive.org/image/iiif/3/{ITEM}%2F{ITEM}_jp2.zip%2F{ITEM}_jp2%2F"
            f"{ITEM}_{page + 1:04d}.jp2/full/max/90/default.jpg")


def check(url):
    error = ""
    for wait in (0, 3, 10):
        time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "sheet-csv/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.read(3) == b"\xff\xd8\xff":
                    return ""
                error = "not a JPEG"
        except Exception as e:
            error = str(e)
    return error


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default="zur-geschichte-der-kostume.csv")
    ap.add_argument("--no-check", action="store_true", help="skip the link check")
    args = ap.parse_args()
    start = datetime.now()

    with urllib.request.urlopen(f"https://archive.org/metadata/{ITEM}/metadata", timeout=60) as r:
        meta = json.load(r)["result"]
    contents = {}
    for number, heading, entry in read("contents"):
        contents.setdefault(number, []).append(heading if entry == "(no description)" else f"{heading}: {entry}")

    rows, warnings = [], []
    for sheet, number, german, title, artist, period, places in read("sheets"):
        page = FIRST_PAGE + 4 * (int(sheet) - 1)
        if number not in contents:
            warnings.append((f"sheet {sheet}", "no contents entry"))
        view = f"https://archive.org/details/{ITEM}/page/n{{}}/mode/1up"
        tags = [t.strip().lower() for t in f"{period}; {places}; costume history".split(";") if t.strip()]
        rows.append(dict(zip(COLS, [
            sheet, title, german, period, places, " | ".join(contents.get(number, [])), NOTES.get(number, ""),
            artist, image(page), image(page + 1), view.format(page), view.format(page + 1), number, ", ".join(tags),
            meta["title"], meta["creator"], meta["publisher"], meta["contributor"],
            f"https://archive.org/details/{ITEM}"])))

    errors = []
    if not args.no_check:
        urls = [r[c] for r in rows for c in ("image_top", "image_bottom")]
        with ThreadPoolExecutor(10) as pool:
            errors = [(u, e) for u, e in zip(urls, pool.map(check, urls)) if e]
    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        w.writerows(rows)

    end = datetime.now()
    log = pathlib.Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    out = [f"Run started : {start:%Y-%m-%d %H:%M:%S}", f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({end - start})",
           f"Input : {ITEM}", f"Output: {args.output}", "", "SUMMARY", f"  Total sheets: {len(rows)}",
           f"  Done this run: {len(rows)}", "  Already done (skipped): 0", "  Skipped on purpose: 0",
           f"  Image links checked: {0 if args.no_check else 2 * len(rows)}", f"  Errors: {len(errors)}"]
    done = [(f"sheet {r['sheet']}", r["title"]) for r in rows]
    for head, items in (("SUCCESSFUL: WRITTEN", done), ("ERRORS", errors), ("WARNINGS", warnings)):
        out += ["", f"{head} ({len(items)})"]
        out += [f"{a}\n    {b}" for a, b in items] or ["(none)"]
    log.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows, {len(errors)} link errors, {len(warnings)} warnings\n{args.output}\n{log}")


if __name__ == "__main__":
    main()
