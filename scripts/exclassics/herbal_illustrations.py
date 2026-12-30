#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# ///
"""
herbal_illustrations.py - Match Gerard's Herbal figure links to their image URLs.

What it does:
- Reads a text file of markdown links to exclassics.com figure anchors, such as
  [Fig. 1. Meadow Grass](https://www.exclassics.com/herbal/herbalv1009.htm#i1).
- Opens each chapter page and pairs every image with the caption printed under
  it (same table column, next row; or the next caption after a lone image).
- Matches each link to a caption on its page by figure number and name, never by
  building the image name from the number, because printed numbers repeat.
- With --check, asks the site for each matched image once.
- Pages are kept in --cache, so a second run does not download them again.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/exclassics/herbal_illustrations.py list.txt --output herbal.csv
    uv run scripts/exclassics/herbal_illustrations.py list.txt --output herbal.csv --check
"""

import argparse
import csv
import difflib
import html
import re
import time
import urllib.parse as up
import urllib.request as ur
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

LINK = re.compile(r"\[(.*?)\]\((https?://\S+)\)\s*$")
VOLUME = re.compile(r"\*\*(Vol\. \d+)\*\*")
TOKEN = re.compile(r"<(/?)(table|tr|td|img|p)\b([^>]*)>|<!--.*?-->|<[^>]*>|([^<]+)", re.I | re.S)
FIGURE = re.compile(r"\s*Fig[.,]?\s*([\d]+[a-z]?)", re.I)
SPLIT = re.compile(r"\s+(?=Fig[.,]?\s*\d+[a-z]?\s*\.)")  # two captions printed on one line
# The page shows these two images swapped; the names printed on the images settle it.
SWAPPED = {"gerardv5ill-2188.jpg": "gerardv5ill-2189.jpg", "gerardv5ill-2189.jpg": "gerardv5ill-2188.jpg"}
COLUMNS = ["volume", "title", "number", "name", "page_url", "chapter", "caption_on_page",
           "image_url", "file_name", "matched_by", "image_check"]


def fetch(url, method="GET", tries=3):
    for attempt in range(tries):
        try:
            req = ur.Request(url, method=method, headers={"User-Agent": "herbal-illustrations/1.0"})
            with ur.urlopen(req, timeout=40) as res:
                return res.status, res.headers.get("Content-Type", ""), res.read()
        except Exception as err:
            last = err
            if getattr(err, "code", None) == 404:
                break
            time.sleep(2 * (attempt + 1))
    raise last


def clean(text):
    return " ".join(html.unescape(text).split())


def key(text):
    """Name without the figure number, trailing (1), punctuation or case."""
    text = re.sub(r"\s*\(\d+\)\s*\.?\s*$", "", clean(text))
    text = re.sub(r"^\s*Fig[.,]?\s*\d*[a-z]?\s*\.?", "", text, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def number(text):
    m = FIGURE.match(clean(text))
    return m.group(1) if m else ""


def pairs(source):
    """[(caption, image src or '', how)] in page order."""
    body = re.sub(r"<style.*?</style>", "", source, flags=re.I | re.S)
    items, table, row, col, buf, where = [], 0, 0, 0, [], None

    def flush():
        text = clean("".join(buf))
        buf.clear()
        if FIGURE.match(text):
            for part in SPLIT.split(text):
                items.append(("cap", part.strip(), where))

    for m in TOKEN.finditer(body):
        close, tag, attrs, text = m.groups()
        if text:
            buf.append(text)
        elif tag:
            tag = tag.lower()
            if tag == "img":
                src = re.search(r'src\s*=\s*"?([^">\s]+)', attrs, re.I)
                if src and "illustrations/" in src.group(1).lower():
                    items.append(("img", src.group(1), where))
                continue
            flush()
            if tag == "table":
                table, row, col = table + 1, 0, 0
                where = None
            elif tag == "tr" and not close:
                row, col = row + 1, 0
            elif tag == "td" and not close:
                col += 1
                where = (table, row, col)
            elif tag == "td":
                where = None
    flush()

    used, out = set(), {}
    for i, (kind, text, at) in enumerate(items):          # image above, same column
        if kind == "cap" and at:
            above = [j for j, (k, _, a) in enumerate(items) if k == "img" and a and j not in used
                     and a[0] == at[0] and a[2] == at[2] and a[1] <= at[1]]
            if above:
                used.add(above[-1])
                out[i] = (items[above[-1]][1], "caption under image")
    left = [i for i in range(len(items)) if i not in used and i not in out]
    runs = []                                             # images in a row, then their captions
    for i in left:
        kind = items[i][0]
        if runs and runs[-1][0] == kind and not any(j in used or j in out for j in range(runs[-1][1][-1], i)):
            runs[-1][1].append(i)
        else:
            runs.append((kind, [i]))
    for (k1, imgs), (k2, texts) in zip(runs, runs[1:]):
        if k1 == "img" and k2 == "cap":
            for img, cap in zip(imgs[-len(texts):], texts):
                used.add(img)
                out[cap] = (items[img][1], "nearest image before caption")
    caps = [(t, *out.get(i, ("", ""))) for i, (k, t, _) in enumerate(items) if k == "cap"]
    spare = [t for j, (k, t, _) in enumerate(items) if k == "img" and j not in used]
    return caps, spare


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--output", default="herbal-illustrations.csv")
    ap.add_argument("--cache", default="herbal-pages")
    ap.add_argument("--check", action="store_true", help="ask the site for every matched image")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    start = datetime.now()
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)

    rows, errors, warnings, volume = [], [], [], "Vol. 1"
    for line in Path(args.input).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if v := VOLUME.fullmatch(line):
            volume = v.group(1)
        elif m := LINK.match(line):
            titles = [t.strip() for t in SPLIT.split(m.group(1))]
            if len(titles) > 1:
                warnings.append((m.group(1), f"one link names {len(titles)} figures, written as {len(titles)} rows"))
            for title in titles:
                rows.append({"volume": volume, "title": title, "number": number(title),
                             "name": re.sub(r"^\s*Fig[.,]?\s*\d+[a-z]?\s*\.?\s*", "", title, flags=re.I),
                             "page_url": m.group(2)})
        elif line:
            errors.append((line, "line is not a figure link"))

    def load(url):
        path = cache / up.urlsplit(url).path.rsplit("/", 1)[-1]
        try:
            if not path.exists():
                path.write_bytes(fetch(url)[2])
            return url, path.read_bytes().decode("cp1252", "replace")
        except Exception as err:
            return url, err

    pages = {}
    with ThreadPoolExecutor(args.workers) as pool:
        for url, source in pool.map(load, dict.fromkeys(up.urldefrag(r["page_url"])[0] for r in rows)):
            pages[url] = source

    # The site splits a few chapters: the figures of herbalv1095.htm are on herbalv1095a.htm.
    for r in rows:
        url, anchor = up.urldefrag(r["page_url"])
        source = pages[url]
        if isinstance(source, str) and up.unquote(anchor) not in source:
            other = url.replace(".htm", "a.htm")
            if other not in pages:
                pages[other] = load(other)[1]
            if isinstance(pages[other], str) and f'name="{up.unquote(anchor)}"' in pages[other]:
                warnings.append((f'{r["title"]} {r["page_url"]}', f"figure is on {other}; link corrected"))
                r["page_url"] = f"{other}#{anchor}"

    for url, source in pages.items():
        mine = [r for r in rows if up.urldefrag(r["page_url"])[0] == url]
        if isinstance(source, Exception):
            if not mine:
                continue
            errors += [(f'{r["title"]} {r["page_url"]}', f"page did not open: {source}") for r in mine]
            continue
        title = re.search(r"<title>(.*?)</title>", source, re.I | re.S)
        chapter = re.sub(r"^Gerard's Herbal( V\d)?\s*-\s*", "", clean(title.group(1))) if title else ""
        caps, spare = pairs(source)
        free = list(range(len(caps)))
        tests = [
            ("number and name", lambda r, c: number(c) == r["number"] and key(c) == key(r["title"])),
            ("name", lambda r, c: key(c) == key(r["title"])),
            ("number and similar name", lambda r, c: number(c) == r["number"] and
             difflib.SequenceMatcher(None, key(c), key(r["title"])).ratio() > 0.6),
            ("number only", lambda r, c: number(c) == r["number"]),
        ]
        for how, test in tests:
            for r in mine:
                if "caption_on_page" in r:
                    continue
                for i in free:
                    if test(r, caps[i][0]):
                        free.remove(i)
                        cap, src, place = caps[i]
                        r["caption_on_page"] = cap
                        if src:
                            r["image_url"] = up.urljoin(url, src)
                            r["file_name"] = src.rsplit("/", 1)[-1]
                            r["matched_by"] = f"{how}; {place}"
                        if how in ("number only", "name"):
                            warnings.append((r["title"], f"matched by {how}: {cap} | {src}"))
                        break
        for r in mine:                                    # image with a link anchor but no caption
            anchor = re.escape(up.unquote(up.urldefrag(r["page_url"])[1]))
            m = re.search(rf'<a name="{anchor}">\s*<img[^>]*?src="([^"]+)"', source, re.I)
            if not r.get("image_url") and m and m.group(1) in spare:
                spare.remove(m.group(1))
                r["image_url"], r["file_name"] = up.urljoin(url, m.group(1)), m.group(1).rsplit("/", 1)[-1]
                r["matched_by"] = "link anchor on the image"
        for r in mine:
            r["chapter"] = chapter
            if not r.get("image_url"):
                errors.append((f'{r["title"]} {r["page_url"]}', "no image matched"))
        for i in free:
            warnings.append((caps[i][0], f"caption on {url} is not in the list | {caps[i][1]}"))
        for src in spare:
            warnings.append((src, f"image on {url} has no caption"))

    for r in rows:
        if new := SWAPPED.get(r.get("file_name")):
            r["image_url"] = r["image_url"].replace(r["file_name"], new)
            r["file_name"], r["matched_by"] = new, "name printed on the image (page has two images swapped)"

    images = list(dict.fromkeys(r["image_url"] for r in rows if r.get("image_url")))
    if args.check:
        def check(url):
            try:
                status, kind, _ = fetch(url, "HEAD")
                return url, "ok" if status == 200 and kind.startswith("image/") else f"{status} {kind}"
            except Exception as err:
                return url, str(err)
        with ThreadPoolExecutor(args.workers) as pool:
            result = dict(pool.map(check, images))
        for r in rows:
            r["image_check"] = result.get(r.get("image_url"), "")
        errors += [(u, f"image did not open: {s}") for u, s in result.items() if s != "ok"]

    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(rows)

    done = [(r["title"], r["image_url"]) for r in rows if r.get("image_url")]
    end = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    with log.open("x", encoding="utf-8") as fh:
        fh.write(f"Run started : {start:%Y-%m-%d %H:%M:%S}\nRun finished: {end:%Y-%m-%d %H:%M:%S} ({end - start})\n"
                 f"Input : {args.input}\nOutput: {args.output}\n\nSUMMARY\n  Total links: {len(rows)}\n"
                 f"  Matched this run: {len(done)}\n  Already done (skipped): 0\n  Skipped on purpose: 0\n"
                 f"  Different images: {len(images)}\n  Errors: {len(errors)}\n  Warnings: {len(warnings)}\n")
        for head, items in (("SUCCESSFUL: MATCHED", done), ("ERRORS", errors), ("WARNINGS", warnings)):
            fh.write(f"\n{head} ({len(items)})\n")
            fh.writelines(f"{a}\n    {b}\n" for a, b in items) if items else fh.write("(none)\n")
    print(f"{len(done)} of {len(rows)} links matched, {len(errors)} errors, {len(warnings)} warnings")
    print(f"Output: {args.output}\nLog: {log}")


if __name__ == "__main__":
    main()
