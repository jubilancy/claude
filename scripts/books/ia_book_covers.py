# /// script
# requires-python = ">=3.11"
# ///
"""ia_book_covers.py - book covers (pre-1931 by default) and metadata from the Internet Archive as CollectionBuilder-CSV rows

Takes the most downloaded books in an Internet Archive collection published 1930 or
earlier, checks that each cover image loads, and saves a thumbnail to thumbs/ for
review. Writes book-covers.csv, left-out.csv and a results-log-*.txt to the current folder.

Usage:
    uv run scripts/books/ia_book_covers.py
    uv run scripts/books/ia_book_covers.py --collection iacl --rows 60 --exclude exclude.txt
    uv run scripts/books/ia_book_covers.py --publisher "McLoughlin" --publisher "Kelmscott" --rows 8
(--from-year and --to-year change the dates; books after 1930 may still be in copyright.
--publisher searches all texts by publisher name, taking --rows books for each. exclude.txt: one "identifier<TAB>reason" per line)
"""
import argparse, csv, html, json, pathlib, re, time, urllib.parse, urllib.request
from datetime import datetime

COLS = ["objectid", "title", "creator", "date", "description", "subject", "source", "identifier",
        "type", "format", "language", "rights", "rightsstatement", "display_template",
        "object_location", "image_small", "image_thumb", "image_alt_text", "publisher", "publisher_searched"]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "book-cover-fetch/1.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def text(value):
    if isinstance(value, list):
        value = "; ".join(map(str, value))
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).split())


def write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--collection", default="iacl")
    ap.add_argument("--rows", type=int, default=60)
    ap.add_argument("--exclude")
    ap.add_argument("--publisher", action="append")
    ap.add_argument("--from-year", type=int, default=1800)
    ap.add_argument("--to-year", type=int, default=1930)
    args = ap.parse_args()
    start = datetime.now()
    skip = {}
    if args.exclude:
        skip = dict(line.split("\t", 1) for line in pathlib.Path(args.exclude).read_text().splitlines() if line)
    done, left, errors, docs, seen = [], [], [], [], set()
    scopes = [f'publisher:("{p}")' for p in args.publisher] if args.publisher else [f"collection:{args.collection}"]
    fields = ["identifier", "title", "creator", "date", "description", "subject", "language", "publisher"]
    for n, scope in enumerate(scopes):
        query = f"{scope} AND mediatype:texts AND date:[{args.from_year}-01-01 TO {args.to_year}-12-31]"
        params = {"q": query, "fl[]": fields, "sort[]": "downloads desc", "rows": args.rows, "output": "json"}
        try:
            url = "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params, doseq=True)
            found = json.loads(get(url))["response"]["docs"]
            for d in found:
                d["searched"] = args.publisher[n] if args.publisher else ""
            docs += found
        except Exception as e:
            errors.append((query, str(e)))
    pathlib.Path("thumbs").mkdir(exist_ok=True)
    for d in docs:
        ident, title = d["identifier"], text(d.get("title"))
        key = re.sub(r"\W+", "", title.lower())
        if ident in skip:
            left.append((ident, skip[ident]))
            continue
        if key in seen:
            left.append((ident, "duplicate title"))
            continue
        base = f"https://archive.org/download/{ident}/page/cover"
        try:
            (pathlib.Path("thumbs") / f"{ident}.jpg").write_bytes(get(base + "_w300.jpg"))
        except Exception as e:
            errors.append((ident, f"cover did not load: {e}"))
            continue
        seen.add(key)
        done.append([f"cover_{len(done) + 1:03}", title, text(d.get("creator")), d["date"][:4],
                     text(d.get("description")), text(d.get("subject")),
                     f"https://archive.org/details/{ident}", ident, "Image;StillImage", "image/jpeg",
                     text(d.get("language")), "Public domain in the United States (published before 1931)" if args.to_year <= 1930 else "Copyright not evaluated",
                     "http://rightsstatements.org/vocab/NoC-US/1.0/" if args.to_year <= 1930 else "http://rightsstatements.org/vocab/CNE/1.0/", "image",
                     base + "_w1200.jpg", base + "_w800.jpg", base + "_w300.jpg", "", text(d.get("publisher")), d["searched"]])
        time.sleep(1)
    write("book-covers.csv", COLS, done)
    write("left-out.csv", ["identifier", "reason"], left + errors)
    end = datetime.now()
    log = f"results-log-{start:%Y-%m-%d_%H%M%S}.txt"

    def section(head, items):
        return [f"{head} ({len(items)})"] + ([f"{a}\n    {b}" for a, b in items] or ["(none)"]) + [""]

    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
             f"Input : {'; '.join(scopes)}", "Output: book-covers.csv, left-out.csv, thumbs/", "",
             "SUMMARY", f"total: {len(docs)}", f"done this run: {len(done)}",
             "already done (skipped): 0", f"skipped on purpose: {len(left)}", f"errors: {len(errors)}", ""]
    lines += section("SUCCESSFUL: WRITTEN", [(r[7], r[0]) for r in done])
    lines += section("SKIPPED ON PURPOSE: duplicate or excluded", left)
    lines += section("ERRORS", errors) + section("WARNINGS", [])
    with open(log, "x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"{len(done)} written, {len(left)} left out, {len(errors)} errors\nLog: {log}")


if __name__ == "__main__":
    main()
