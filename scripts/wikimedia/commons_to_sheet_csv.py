#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "requests",
#     "pyyaml",
# ]
# ///
"""
commons_to_sheet_csv.py - Wikimedia Commons links (images, categories, galleries) -> CSV with the columns of the "all images" Google Sheet tab.

What it does:
- Finds every link in the input files. Any text works: one link per line, pasted text, markdown.
- Accepts these links:
    File: pages            commons.wikimedia.org/wiki/File:...  (Wikipedia File: pages too, if the image is on Commons)
    open image viewers     .../wiki/Anything#/media/File:...    (gives that one image)
    direct image links     upload.wikimedia.org/... and thumb.wikimedia.org/... (full size or thumbnail)
    Category: pages        every image in the category and in all its sub-categories
    gallery pages          commons.wikimedia.org/wiki/Walter_Crane
  Any other link is skipped on purpose and listed in the log.
- Writes one row per image: source_file, file_name, collection, title, description, creator, image_url, link, source_page, source_name.
    source_file   the input file the link was in
    collection    the category, sub-category or gallery the image was found in (for a single image: its first visible category)
    image_url     the full-size image (for TIFF, which browsers can't show, a JPG up to 1920 px wide)
    link          the image's page on Commons
    source_page   the link you gave
    source_name   the name of the page you linked, e.g. Category:17th-century_bookbinding, also for images found in
                  its sub-categories. An image found through several links lists each name, separated by " | "
- An image is written once, however many links or sub-categories lead to it. PDF, DjVu, audio and video files are skipped.
- Writes rows as it goes, one request at a time, and waits when Wikimedia asks it to slow down.
- Every run writes a NEW commons-sheet_<timestamp>.csv, and results-log-<timestamp>.txt in the current folder.
- Uses the request, category and text helpers in commons_to_csv.py (same folder). That script gives more
  columns: license, sizes, tags and taxonomy.

Usage:
    uv run scripts/wikimedia/commons_to_sheet_csv.py                          # reads ./urls.txt
    uv run scripts/wikimedia/commons_to_sheet_csv.py links.md more-links.txt  # any text files with links in them
    uv run scripts/wikimedia/commons_to_sheet_csv.py links.md --subcats 0     # no sub-categories (1 = one level down, ...)
    uv run scripts/wikimedia/commons_to_sheet_csv.py links.md --limit 100     # at most 100 images per category, sub-category or gallery
    uv run scripts/wikimedia/commons_to_sheet_csv.py links.md --output out_dir
"""

import argparse
import csv
import os
import re
import signal
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path

from commons_to_csv import BATCH, COMMONS_API, DEFAULT_UA, Client, SkipUrl, chunks, clean_url, plain, visible_categories

COLUMNS = ["source_file", "file_name", "collection", "title", "description", "creator", "image_url", "link", "source_page", "source_name"]
WIKI_HOST = re.compile(r"(?:[a-z-]+\.)?(?:wikipedia|wikimedia|wikisource|wikibooks|wikiquote|wikivoyage|wiktionary|wikidata|wikinews|wikiversity)\.org")
UPLOAD_PATH = re.compile(r"/wikipedia/([^/]+)/(thumb/)?(?:archive/)?[0-9a-f]/[0-9a-f]{2}/([^/]+)")
NOT_WEB_IMAGES = ("image/tiff", "image/x-xcf")
OTHER_NAMESPACES = {"special", "user", "commons", "template", "help", "talk", "module", "mediawiki", "creator", "institution", "portal", "data"}


# --------------------------------------------------------------------------
# Links
# --------------------------------------------------------------------------

def find_links(text: str) -> list[str]:
    """Every http(s) link in any text. A closing bracket that was never opened ends the link (markdown)."""
    links = []
    for m in re.finditer(r'https?://[^\s<>"\]|`]+', text):
        depth, end = 0, len(m[0])
        for i, ch in enumerate(m[0]):
            depth += (ch == "(") - (ch == ")")
            if depth < 0:
                end = i
                break
        links.append(m[0][:end].rstrip(".,;*"))
    return links


def parse_link(url: str) -> tuple[str, str, str]:
    """Return (kind, title, wiki host) with kind file, category or gallery; raise SkipUrl for anything else."""
    p = urllib.parse.urlsplit(url)
    host = re.sub(r"\.m\.", ".", p.netloc.lower()).removeprefix("www.")
    if host in ("upload.wikimedia.org", "thumb.wikimedia.org"):
        m = UPLOAD_PATH.match(p.path)
        if not m:
            raise SkipUrl("not an image address this script can read")
        if m[1] != "commons":
            raise SkipUrl(f"image is stored on the “{m[1]}” wiki, not on Commons")
        return "file", "File:" + urllib.parse.unquote(m[3]).replace("_", " "), "commons.wikimedia.org"
    if not WIKI_HOST.fullmatch(host):
        raise SkipUrl("not a Wikimedia link")
    viewer = re.match(r"/media/(.+)", urllib.parse.unquote(p.fragment))
    if viewer:
        title = viewer[1]
    elif p.path.startswith("/wiki/"):
        title = urllib.parse.unquote(p.path[len("/wiki/"):])
    else:
        title = (urllib.parse.parse_qs(p.query).get("title") or [""])[0]
    title = title.replace("_", " ").strip()
    ns, sep, name = title.partition(":")
    ns = ns.strip().lower()
    if viewer and sep and name:  # the viewer only opens files; the prefix can be in another language
        ns = "file"
    if ns in ("file", "image") and name:
        return "file", "File:" + name.strip(), host
    if host != "commons.wikimedia.org":
        raise SkipUrl("not a File: page (articles and categories are only read on Commons)")
    if ns == "category" and name:
        return "category", "Category:" + name.strip(), host
    if not title or title == "Main Page" or (sep and (ns in OTHER_NAMESPACES or ns.endswith(" talk"))):
        raise SkipUrl("not an image, category or gallery page")
    return "gallery", title, host


# --------------------------------------------------------------------------
# Commons
# --------------------------------------------------------------------------

def file_pages(client: Client, titles: list[str]) -> dict[str, dict | None]:
    """File titles -> page with image info (None when Commons has no such file). Follows renames."""
    out, todo = {}, list(dict.fromkeys(titles))
    for size in (BATCH, 10, 1):  # a big answer can be cut short; ask again for what was left out
        left = []
        for group in chunks(todo, size):
            q = client.get(COMMONS_API, action="query", titles="|".join(group), redirects="1", prop="imageinfo",
                           iiprop="url|mime|extmetadata", iiurlwidth=1920).get("query", {})
            moved = {x["from"]: x["to"] for key in ("normalized", "redirects") for x in q.get(key, [])}
            pages = {p["title"]: p for p in q.get("pages", [])}
            for t in group:
                end = t
                for _ in range(5):
                    end = moved.get(end, end)
                page = pages.get(end)
                if page and page.get("imageinfo"):
                    out[t] = page
                elif page and (page.get("missing") or page.get("invalid")):
                    out[t] = None
                else:
                    left.append(t)
        todo = left
        if not todo:
            break
    out.update({t: None for t in todo})
    return out


def on_commons(client: Client, host: str, titles: list[str]) -> set[str]:
    """Which File: titles of another wiki are really Commons images (a wiki can have its own file with the same name)."""
    shared = set()
    for group in chunks(titles):
        q = client.get(f"https://{host}/w/api.php", action="query", titles="|".join(group), prop="imageinfo", iiprop="mime").get("query", {})
        names = {x["to"]: x["from"] for x in q.get("normalized", [])}
        shared.update(names.get(p["title"], p["title"]) for p in q.get("pages", []) if p.get("imagerepository") == "shared")
    return shared


def list_page(client: Client, kind: str, title: str, limit: int) -> tuple[list[str], list[str]] | None:
    """(file titles, sub-category titles) of one category or gallery page; None when the page does not exist."""
    files, subcats, cont = [], [], {}
    while True:
        if kind == "category":
            body = client.get(COMMONS_API, action="query", list="categorymembers", cmtitle=title, cmtype="subcat|file",
                              cmprop="title|type", cmlimit="500", **cont)
            for m in body["query"]["categorymembers"]:
                (subcats if m["type"] == "subcat" else files).append(m["title"])
        else:
            body = client.get(COMMONS_API, action="query", titles=title, redirects="1", prop="images", imlimit="500", **cont)
            page = body["query"]["pages"][0]
            if page.get("missing") or page.get("invalid"):
                return None
            files += [i["title"] for i in page.get("images", [])]
        cont = body.get("continue", {})
        if not cont or (limit and len(files) >= limit):  # sub-categories are listed before files
            return (files[:limit] if limit else files), subcats


def text_of(info: dict, key: str) -> str:
    """Metadata as plain text, links reduced to their words."""
    value = str((info.get("extmetadata", {}).get(key) or {}).get("value", ""))
    value = re.sub(r"<(style|script)\b.*?</\1>", "", value, flags=re.I | re.S)  # page styling is not text
    text = plain(re.sub(r"</?a\b[^>]*>", "", value))
    return re.sub(r"^==\s*Summary\s*==\s*", "", text)  # a wiki heading left in; a sheet would read "=" as a formula


def make_row(page: dict, source_file: str, collection: str, source_page: str, source_name: str) -> dict:
    info = page["imageinfo"][0]
    name = page["title"].split(":", 1)[1]
    image = info["url"]
    if info.get("mime") in NOT_WEB_IMAGES and info.get("thumburl"):
        image = info["thumburl"]
    return {
        "source_file": source_file,
        "file_name": name.replace(" ", "_"),
        "collection": collection,
        "title": text_of(info, "ObjectName") or name.rsplit(".", 1)[0],
        "description": text_of(info, "ImageDescription"),
        "creator": text_of(info, "Artist"),
        "image_url": clean_url(image),
        "link": clean_url(info.get("descriptionurl", "")),
        "source_page": source_page,
        "source_name": source_name,
    }


# --------------------------------------------------------------------------
# Results log
# --------------------------------------------------------------------------

def write_log(path: Path, started: datetime, inputs, output: Path, rows: int, total: int, lists, interrupted: bool) -> None:
    finished = datetime.now()
    lines = [
        "commons_to_sheet_csv results log",
        f"Run started : {started:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.0f}s)" + ("  INTERRUPTED: not every link was read" if interrupted else ""),
        f"Input       : {', '.join(map(str, inputs))}",
        f"Output file : {output}",
        "",
        "SUMMARY",
        f"  Links found : {total}",
        f"  Rows written: {rows}",
        *(f"  {heading.capitalize()}: {len(items)}" for heading, items in lists),
    ]
    for heading, items in lists:
        lines += ["", f"{heading} ({len(items)})"]
        lines += [f"  {item}\n    {detail}" for item, detail in items] or ["  (none)"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Wikimedia Commons links -> CSV with the columns of the 'all images' sheet tab.")
    ap.add_argument("inputs", nargs="*", default=["urls.txt"], help="Text files with links in them (default: urls.txt)")
    ap.add_argument("--output", default=".", help="Folder for the CSV (default: current folder)")
    ap.add_argument("--subcats", type=int, default=None, help="Read sub-categories only this many levels down, 0 = none (default: all levels)")
    ap.add_argument("--limit", type=int, default=0, help="At most this many files per category, sub-category or gallery (default: all)")
    ap.add_argument("--delay", type=float, default=1.0, help="Seconds between requests (default 1)")
    ap.add_argument("--user-agent", default=os.environ.get("WIKI_USER_AGENT", DEFAULT_UA), help="Name sent to Wikimedia (or set WIKI_USER_AGENT)")
    args = ap.parse_args()

    def stop(*_):
        """Being stopped still writes the log. uv passes the signal on a second time, so later ones are ignored."""
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, signal.SIG_IGN)
        raise KeyboardInterrupt

    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, stop)
    sys.stdout.reconfigure(line_buffering=True)
    started = datetime.now()
    written, seen_before, skipped, not_images, errors, warnings = [], [], [], [], [], []

    jobs = []  # (link, source file, kind, title, host)
    total, seen_targets = 0, {}
    for name in args.inputs:
        try:
            links = find_links(Path(name).read_text(encoding="utf-8-sig", errors="replace"))
        except OSError as e:
            errors.append((name, f"could not read the file: {e.strerror}"))
            continue
        if not links:
            warnings.append((name, "no links in this file"))
        for link in links:
            total += 1
            try:
                kind, title, host = parse_link(link)
            except (SkipUrl, ValueError) as e:
                skipped.append((link, str(e)))
                continue
            key = (title, host)
            if key in seen_targets:
                seen_before.append((link, f"same page as {seen_targets[key]}"))
                continue
            seen_targets[key] = link
            jobs.append((link, Path(name).name, kind, title, host))

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    while True:
        csv_path = out_dir / f"commons-sheet_{started:%Y-%m-%d_%H%M%S}.csv"
        log_path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
        if not csv_path.exists() and not log_path.exists():
            break
        started = datetime.fromtimestamp(started.timestamp() + 1)

    client = Client(args.user_agent, args.delay)
    rows, interrupted = [], False
    row_of = {}  # page id and file title -> its row, or None for a file that is not an image
    ready, first_cat = {}, {}  # single images are looked up 50 at a time: title -> page, page id -> category

    def prepare(start: int):
        """Look up the next 50 single-image links together."""
        group = [j for j in jobs[start:] if j[2] == "file" and (j[3], j[4]) not in ready][:BATCH]
        for host in {j[4] for j in group}:
            titles = [j[3] for j in group if j[4] == host]
            shared = set(titles) if host == "commons.wikimedia.org" else on_commons(client, host, titles)
            pages = file_pages(client, [t for t in titles if t in shared]) if shared else {}
            ready.update({(t, host): pages.get(t) for t in titles})
        ids = [p["pageid"] for j in group if (p := ready[(j[3], j[4])])]
        first_cat.update({pid: (c[0] if c else "") for pid, c in visible_categories(client, ids).items()})

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()

        def seen(key, name: str, link: str) -> bool:
            """Was this file met before? Then only add the new source name to its row."""
            if key not in row_of:
                return False
            row = row_of[key]
            if row and name not in row["source_name"].split(" | "):
                row["source_name"] += f" | {name}"
                seen_before.append((row["link"], f"from {link}, already written from {row['source_page']}; {name} added to its source_name"))
            return True

        def add(page, source_file, collection, link, name) -> None:
            """Write one image, or note why not."""
            if seen(page["pageid"], name, link):
                return
            mime = page["imageinfo"][0].get("mime") or ""
            if not mime.startswith("image/") or "djvu" in mime:
                row = None
                not_images.append((page["title"], f"{mime or 'unknown type'}, from {link}"))
            else:
                row = make_row(page, source_file, collection, link, name)
                writer.writerow(row)
                rows.append(row)
            row_of[page["pageid"]] = row_of[page["title"]] = row

        def read_place(kind, place, source_file, link, name) -> tuple[int, list[str]]:
            """Write the images of one category or gallery. Returns (files found, sub-categories)."""
            listing = list_page(client, kind, place, args.limit)
            if listing is None:
                raise RuntimeError("no such page on Commons")
            files, subcats = listing
            for group in chunks([t for t in files if not seen(t, name, link)]):
                pages = file_pages(client, group)
                for t in group:
                    if pages[t]:
                        add(pages[t], source_file, place.removeprefix("Category:"), link, name)
                    else:
                        warnings.append((t, f"no image information on Commons, from {link}"))
                f.flush()
                print(f"    {len(rows)} rows in the CSV")
            return len(files), subcats

        try:
            for n, (link, source_file, kind, title, host) in enumerate(jobs):
                print(f"[{n + 1}/{len(jobs)}] {link}")
                before = len(rows)
                name = title.replace(" ", "_")
                try:
                    if kind == "file":
                        if (title, host) not in ready:
                            prepare(n)
                        page = ready[(title, host)]
                        if page is None:
                            raise RuntimeError("no such image on Commons")
                        add(page, source_file, first_cat.get(page["pageid"], ""), link, name)
                        if len(rows) > before:
                            written.append((link, "1 row"))
                    else:
                        queue, visited, found, failed = [(title, 0)], {title}, 0, 0
                        while queue:
                            place, level = queue.pop(0)
                            try:
                                count, subcats = read_place(kind, place, source_file, link, name)
                            except Exception as e:
                                if level == 0:
                                    raise
                                print(f"  ERROR in {place}: {e}", file=sys.stderr)
                                errors.append((place, f"{e} (a sub-category of {link})"))
                                failed += 1
                                continue
                            found += count
                            if args.subcats is None or level < args.subcats:
                                new = [c for c in subcats if c not in visited]
                                visited.update(new)
                                queue += [(c, level + 1) for c in new]
                            print(f"  {place}: {len(rows) - before} rows so far, {len(queue)} sub-categories to go")
                        detail = f"{len(rows) - before} rows from {found} files in {len(visited) - failed} page(s)"
                        if len(rows) > before:
                            written.append((link, detail))
                        else:
                            warnings.append((link, f"0 new rows ({found} files found)"))
                except Exception as e:
                    print(f"  ERROR: {e}", file=sys.stderr)
                    errors.append((link, f"{e}" + (f" ({len(rows) - before} rows were written first)" if len(rows) > before else "")))
                f.flush()
        except KeyboardInterrupt:
            interrupted = True
            print("\nInterrupted: the rows so far are kept.")
        finally:
            f.seek(0)  # write the rows again: some got more source names after they were first written
            f.truncate()
            writer.writeheader()
            writer.writerows(rows)
            write_log(log_path, started, args.inputs, csv_path, len(rows), total, [
                ("SUCCESSFUL: WRITTEN", written),
                ("SUCCESSFUL: SKIPPED, ALREADY SEEN IN THIS RUN", seen_before),
                ("SKIPPED ON PURPOSE: LINK NOT SUPPORTED", skipped),
                ("SKIPPED ON PURPOSE: NOT AN IMAGE FILE", not_images),
                ("ERRORS", errors),
                ("WARNINGS", warnings),
            ], interrupted)

    print(f"\nDone: {len(rows)} rows from {len(written)} link(s), {len(skipped)} skipped, {len(errors)} failed. ({client.requests_made} requests)")
    print(f"CSV: {csv_path}\nLog: {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
