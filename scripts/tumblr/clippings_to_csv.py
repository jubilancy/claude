#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
clippings_to_csv.py - saved markdown clippings (stock galleries, ebooks, GIF posts) -> one CSV per kind.

What it does:
- Recognises each file by its content, not its name:
    superstock.csv     SuperStock story pages, one row per item
    istock.csv         iStock illustration pages, one row per category or image
    illustrations.csv  Project Gutenberg / exclassics image lists, one row per illustration
    books.csv          title, author and other details of each book in those lists
    gutenberg-links.csv  links to other ebooks, authors, shelves and subjects
    plates.csv         Wikipedia plate tables, one row per image
    gifs.csv           Medium GIF posts, one row per GIF
- Illustration titles are paired with image files only when the link, or the page number
  in the file name, says so. The "matched_by" column tells how; unpaired titles keep a row.
- With --pages, unpaired titles are looked up in saved copies of the ebooks (the
  pg42190-images.html pages of Project Gutenberg, saved as 42190.html).
- all-images.csv: every row above that has an image, in one list with the file it came
  from; files with the fewest images come first.
- left-out.csv: every link and line of text that is in no other CSV, with the reason.
- Makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/tumblr/clippings_to_csv.py page.md another.md
    uv run scripts/tumblr/clippings_to_csv.py page.md --pages ebooks/
"""

import argparse
import csv
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

COLUMNS = {
    "superstock": ["collection", "item_id", "description", "image_url", "item_page",
                   "source_page", "source_file"],
    "istock": ["section", "title", "description", "keywords", "image_url", "link", "source_file"],
    "illustrations": ["book", "author", "number", "illustration", "page", "image_url",
                      "large_image_url", "place_in_book", "matched_by", "book_page", "source_file"],
    "books": ["book", "author", "illustrator", "translator", "other_people", "release_date",
              "language", "original_publication", "isbn", "credits", "book_page", "images",
              "source_file"],
    "gutenberg-links": ["list", "kind", "link", "book", "source_file"],
    "plates": ["plate", "plate_title", "image_title", "text", "image_url", "file_page",
               "source_page", "source_file"],
    "gifs": ["number", "text_before", "source_item", "source_item_link", "image_url",
             "credit", "source_file"],
    "left-out": ["source_file", "content", "reason"],
}
IMAGE_COLUMNS = ["source_file", "file_name", "collection", "title", "description", "creator", "image_url",
                 "link", "source_page"]
URL = re.compile(r"https?://(?:\\[()]|[^\s()<>|\"\]])+")
IMAGE = re.compile(r"\[!\[(.*?)\]\((https?://[^\s)]+)\)\s*\]\((https?://[^\s)]+)", re.S)
LINK = re.compile(r"\[([^\[\]]*)\]\((https?://(?:\\[()]|[^\s()])+)")
FIELDS = {"author": "author", "illustrator": "illustrator", "translator": "translator",
          "other": "other_people", "release date": "release_date", "language": "language",
          "original publication": "original_publication", "isbn (html)": "isbn",
          "credits": "credits"}


TARGET = r'\((?:\\.|"[^"]*"|[^()"\\])*\)'  # the (address "title") part of a markdown link


def plain(text):
    text = re.sub(r"!\[[^\]]*\]" + TARGET, "", text)
    text = re.sub(r"\[\[\d+\]\]" + TARGET, "", text)
    text = re.sub(r"\[([^\[\]]*)\]" + TARGET, r"\1", text)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"\*\*|__|(?<!\w)_|_(?!\w)|^#+\s*|^==|==$", "", text, flags=re.M)
    return re.sub(r"[ \t\u00a0]+", " ", text).strip()


def superstock(text, name, out):
    source = re.search(r'^source: "?([^"\n]+)', text, re.M)
    story = re.search(r"<www\.superstock\.com_story_([\w-]+?)(?:_\d+)?\.md>", text)
    page = source[1] if source else f"https://www.superstock.com/story/{story[1]}" if story else ""
    collection = next((x for x in re.findall(r"^#+ (.+)$", text, re.M) if x != "Untitled"), "")
    seen = set()
    for alt, image, link in IMAGE.findall(text):
        if link in seen:
            out["left-out"].append([name, image, "repeat of an item already in the superstock tab"])
            continue
        seen.add(link)
        out["superstock"].append([collection, link.rsplit("/", 1)[1], plain(alt).lstrip("\ufeff"),
                                  image, link, page, name])


def istock(text, name, out):
    section = "Browse by category"
    blocks = re.split(r"\n(?=\[!\[|#+ |More |---)", text.split("\n---\n", 1)[-1])
    for block in blocks:
        if block.startswith("## "):
            section = block.splitlines()[0].strip("# ")
        elif block.startswith("More "):
            section = block.splitlines()[0].rstrip(":")
            for title, link in LINK.findall(block):
                out["istock"].append([section, title, "", "", "", link, name])
        elif block.startswith("[!["):
            image = re.match(r"\[!\[(.*?)\]\((https?://[^\s)]+)\)", block, re.S)
            links = LINK.findall(block[image.end():])
            title, link = links[0]
            keywords = re.findall(r"^- \[([^\]]*)\]", block, re.M)
            alt = plain(image[1])
            out["istock"].append([section, title, "" if alt == title else alt,
                                  ", ".join(keywords), image[2], link, name])


def plates(text, name, out):
    source = URL.search(text)[0]
    plate = title = ""
    for line in text.splitlines():
        if not line.startswith("|") or re.match(r"\|\s*---", line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split(" |")]
        if re.match(r"Plate \d", cells[0]):
            plate, title = cells[0], plain(cells[1])
            continue
        plate_text = ""
        images = [IMAGE.search(c) for c in cells]
        if len(cells) > 1 and not images[1]:  # the text sits beside its image
            plate_text = plain(cells[1])
        for cell, image in zip(cells, images):
            if image:
                words = plain(cell.partition("<br>")[2])
                out["plates"].append([plate, title, image[1], words or plate_text,
                                      image[2], image[3], source, name])


def gifs(text, name, out):
    credit = re.search(r"credits to: (.*)", text)
    credit = " ".join(x for m in LINK.findall(credit[1]) for x in m) if credit else ""
    before, rows = [], []
    for line in (x.strip() for x in text.splitlines()):
        image = re.match(r"!\[[^\]]*\]\((\S+?)\)$", line)
        if image:
            rows.append([len(rows) + 1, "\n".join(before), "", "", image[1], credit, name])
            before = []
        elif not line or line.startswith(("Press enter", "credits to", "[](")):
            continue
        elif rows and not before and not rows[-1][2] and re.match(r"\[[^_]", line) and \
                not re.sub(r"\[[^\]]*\]\([^)]*\)|[;. ]", "", line):
            links = LINK.findall(line)
            rows[-1][2] = "; ".join(t for t, _ in links)
            rows[-1][3] = "\n".join(u for _, u in links)
        else:
            before.append(plain(line))
    out["gifs"] += rows
    out["left-out"] += [[name, x, "text after the last GIF"] for x in before]


def page_of(filename):
    """Page number in names like ill_pg_020_sml.jpg. Bare numbers (illus026) are not page numbers."""
    found = re.search(r"pg_(\d+|[ivxl]+)", filename)
    return found[1].lstrip("0") if found else ""


def web_page(pages, home, images):
    """What a saved ebook page says: {place in book: image files, in order}."""
    number = re.search(r"/(\d+)/?$", home)
    saved = Path(pages) / f"{number[1]}.html" if pages and number else None
    if not saved or not saved.is_file():
        return {}
    files = {u.rsplit("/", 1)[1]: u for u in images}
    places, on_page, anchor, waiting = defaultdict(list), [], "", []
    for tag in re.findall(r"<(?:a|img|span|div|p|h\d)\b[^>]*>", saved.read_text(encoding="utf-8")):
        spot = re.search(r'\b(?:id|name)="([^"]+)"', tag)
        source = re.search(r'\bsrc="images/([^"]+)"', tag)
        if source and source[1] in files:
            url = files[source[1]]
            on_page.append((anchor, url))
            for place in waiting + ([spot[1]] if spot else []):
                places[place].append(url)
            waiting = []
        elif spot and spot[1].startswith("page_"):
            anchor, waiting = spot[1], []
        elif spot:
            waiting.append(spot[1])  # an anchor that stands just before its image
    # Files are often numbered by scanned page, a fixed step away from the printed page.
    steps = Counter()
    for anchor, url in on_page:
        numbers = re.search(r"(\d+)[a-z]?\.\w+$", url), re.search(r"page_(\d+)$", anchor)
        if all(numbers):
            steps[int(numbers[0][1]) - int(numbers[1][1])] += 1
    step, agree = steps.most_common(1)[0] if steps else (0, 0)
    for anchor, url in on_page:
        number = re.search(r"(\d+)[a-z]?\.\w+$", url)
        if number and agree > 0.75 * sum(steps.values()):
            anchor = f"page_{int(number[1]) - step}"
        places[anchor].append(url)
    return places


def book(title, author, text, name, out, pages=None):
    """One book: its details, its named illustrations and its image files."""
    details = {}
    for key, value in re.findall(r"^\*\*([^*\n]+)\*\*:\s*(.+)$", text, re.M):
        if key.lower() in FIELDS:
            details[FIELDS[key.lower()]] = plain(value)
    author = details.get("author", author)
    urls = list(dict.fromkeys(URL.findall(text)))
    home = next((u for u in urls if re.search(r"/epub/\d+/$|/ebooks/\d+$|\.htm$", u)), "")
    images = [u for u in urls if re.search(r"\.(jpe?g|png|gif)$", u)]
    large = {u.replace(".l.gif", ".gif"): u for u in images if u.endswith(".l.gif")}
    images = [u for u in images if u.replace(".l.gif", ".gif") == u or
              u.replace(".l.gif", ".gif") not in images]

    named = []  # number, title, page, link
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.startswith("|") else []
        links = LINK.findall(line)
        if cells and links:
            url = links[0][1]
            if "/images/" in url:
                named.append(["", links[0][0], re.sub(r"(?<=\d)[ivxl]+$", "", plain(cells[-1])), url])
            else:
                number = cells[0].rstrip(".—") if len(cells) == 3 else ""
                named.append([number, cells[-2], re.sub(r"\{.*", "", plain(cells[-1])).rstrip("."), url])
        elif not cells:
            named += [["", t, "", u] for t, u in links if "-images.html#" in u]
    for alt, url in re.findall(r"(?<!\[)!\[(.+?)\]\((https?://\S+?)\)", text):
        if alt != "Illustration:":  # a label with no title
            named.append(["", alt, "", url])
    for alt, url in re.findall(r"(?<!!)\[\s*Il+ustration:\s*(.*?)\]\((https?://\S+?)\)", text, re.S):
        named.append(["", alt, "", url])

    by_page = defaultdict(list)
    for url in images:
        by_page[page_of(url.rsplit("/", 1)[1])].append(url)
    places = web_page(pages, home, images)
    turn = Counter()
    titles_on = Counter(n[3].rsplit("page_", 1)[1] for n in named if "#page_" in n[3])
    rows, used = [], set()
    for number, words, page, url in named:
        image, place, how = "", "", ""
        if url in images:
            image, how = url, "image link in the file"
        elif "/images/" in url:
            place = url
            image = next((u for u in images if u.rsplit(".", 1)[0] == url), "")
            how = "same file name" if image else ""
            parts = [u for u in images if re.fullmatch(re.escape(url) + r"[a-z]\.\w+", u)]
            if not image and parts:  # one plate saved as several files
                for part in parts:
                    used.add(part)
                    rows.append([title, author, number, plain(words), page, part, "", place,
                                 "same file name, plate in parts", home, name])
                continue
            found = places.get(url.rsplit("/", 1)[1], [])
            if not image and len(found) == 1:
                image, how = found[0], "place in the ebook page"
        else:
            place = url
            spot = url.rsplit("page_", 1)[1] if "#page_" in url else ""
            files = by_page.get(spot, []) if spot else []
            if len(files) == titles_on[spot] == 1:
                image, how = files[0], "page number in the file name"
            elif not spot:
                found = places.get(url.rsplit("#", 1)[1], [])
                image, how = (found[0], "place in the ebook page") if len(found) == 1 else ("", "")
            elif len(places.get(url.rsplit("#", 1)[1], [])) == titles_on[spot]:
                image = places[url.rsplit("#", 1)[1]][turn[spot]]
                turn[spot] += 1
                how = "place in the ebook page" if titles_on[spot] == 1 else \
                    "place in the ebook page, in order"
        used.add(image)
        rows.append([title, author, number, plain(words), page, image, large.get(image, ""), place,
                     how or "not matched to an image file", home, name])
    for url in images:
        if url not in used:
            rows.append([title, author, "", "", "", url, large.get(url, ""), "",
                         "image file only, no title in the file", home, name])
    out["illustrations"] += rows
    out["books"].append([title, author] + [details.get(k, "") for k in COLUMNS["books"][2:10]] +
                        [home, len(images), name])


def split_by(heading):
    heading = re.sub(r"\*\*Title\*\*:|The Project Gutenberg eBook of|[#*]", "", heading).strip()
    found = re.match(r"(.+?) by ([A-Z][\w. -]+)$", heading)
    if found:
        return found[1].strip('"'), found[2]
    return heading, ""


def books(text, name, out, pages=None):
    chunks = re.split(r"\n(?=#+ .*(?:Title\*\*|eBook of| by |\*\*A |Hurly))", text)
    if len(chunks) > 3:  # a list of books; the first chunk is loose links
        head, chunks = chunks[0], chunks[1:]
        titles = {re.search(r"/epub/(\d+)/", c)[1]: split_by(c.splitlines()[0])[0] for c in chunks}
        group = ""
        for line in (x.strip() for x in head.splitlines()):
            if line == "```":
                group = ""
            elif line.startswith("# finished"):
                group = "finished"
            elif line.startswith("http"):
                kind = re.search(r"/ebooks/(author|bookshelf|subject)/", line)
                number = re.search(r"/ebooks/(\d+)", line)
                out["gutenberg-links"].append(
                    [group or "other links", kind[1] if kind else "book" if number else "other site",
                     line, titles.get(number[1], "") if number else "", name])
        for chunk in chunks:
            book(*split_by(chunk.splitlines()[0]), chunk, name, out, pages)
        return
    title = re.search(r"^\*\*Title\*\*:\s*(.+)$", text, re.M)
    title, author = (title[1], "") if title else split_by(Path(name).stem)
    if "exclassics" in text:
        title = re.search(r"^\*\*(.+?)\s*$", text, re.M)[1]
        people = {k: re.search(rf"^\*\*{k} by (.+?)\*\*$", text, re.M)[1]
                  for k in ("Translated", "Illustrated")}
        author = re.search(r"^by\s*\n(.+)$", text, re.M)[1]
        text += f"\n**Translator**: {people['Translated']}\n**Illustrator**: {people['Illustrated']}\n"
    book(title, author, text, name, out, pages)


def leftovers(text, name, out):
    """Everything of this file that no other CSV holds."""
    cells = [str(c) for kind, rows in out.items() for r in rows if r[-1] == name or
             (kind == "left-out" and r[0] == name) for c in r]
    have = {u for c in cells for u in URL.findall(c)}
    letters = "".join(re.sub(r"\W+", "", plain(c)) for c in cells)
    body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    for url in dict.fromkeys(URL.findall(body)):
        if url not in have:
            words = next((t for t, u in LINK.findall(body) if u == url), "")
            out["left-out"].append([name, f"{words} {url}".strip(), "link not used in a row"])
    for line in dict.fromkeys(re.sub(r"\]" + TARGET, "]", x).strip() for x in body.splitlines()):
        pieces = [re.sub(r"^\W*(?:Il+ustration|\*\*[^*]+\*\*): ?|\{\w+\}", "", x) for x in line.split("|")]
        pieces = [re.sub(r"\W+", "", URL.sub("", plain(x))) for x in pieces]
        if any(x and x not in letters and not re.fullmatch(r"\d+[ivxl]*", x) for x in pieces):
            out["left-out"].append([name, plain(line), "text not used in a row"])


def file_name(url):
    """The image's own file name, without the size prefix of Wikimedia thumbnails."""
    return re.sub(r"^\d+px-", "", unquote(urlsplit(url).path.rsplit("/", 1)[1]))


def all_images(out):
    """One list of every image: file, file name, collection, title, description, creator, image, link, source."""
    def rows(kind):
        return (dict(zip(COLUMNS[kind], row)) for row in out[kind])

    found = defaultdict(list)
    for r in rows("superstock"):
        found[r["source_file"]].append([r["collection"], "", r["description"], "", r["image_url"],
                                        r["item_page"], r["source_page"]])
    for r in rows("istock"):
        found[r["source_file"]].append([r["section"], r["title"], r["description"], "",
                                        r["image_url"], r["link"], ""])
    for r in rows("illustrations"):
        found[r["source_file"]].append([r["book"], r["illustration"], "", r["author"], r["image_url"],
                                        r["place_in_book"], r["book_page"]])
    for r in rows("plates"):
        title = ": ".join(filter(None, [r["plate"], r["image_title"] or r["plate_title"]]))
        found[r["source_file"]].append([Path(r["source_file"]).stem, title, r["text"], "",
                                        r["image_url"], r["file_page"], r["source_page"]])
    for r in rows("gifs"):
        found[r["source_file"]].append([Path(r["source_file"]).stem, r["source_item"],
                                        r["text_before"], r["credit"], r["image_url"],
                                        r["source_item_link"], ""])
    return [[name, file_name(row[4])] + row for name, group in sorted(found.items(), key=lambda x: len(x[1]))
            for row in group if row[4]]


def convert(text, name, out, pages=None):
    if "superstock.com/asset/" in text:
        superstock(text, name, out)
    elif "istockphoto.com/" in text:
        istock(text, name, out)
    elif "commons.wikimedia.org/wiki/File:" in text:
        plates(text, name, out)
    elif "miro.medium.com/" in text:
        gifs(text, name, out)
    elif "gutenberg.org/" in text or "exclassics.com/" in text:
        books(text, name, out, pages)
    else:
        raise ValueError("no known layout")
    leftovers(text, name, out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--pages", help="folder of saved ebook pages named by ebook number, like 42190.html")
    args = ap.parse_args()

    started = datetime.now()
    out = {kind: [] for kind in ["all-images", *COLUMNS]}
    done, errors = [], []
    for path in args.files:
        name = Path(path).name
        part = {kind: [] for kind in COLUMNS}
        try:
            convert(Path(path).read_text(encoding="utf-8-sig"), name, part, args.pages)
        except Exception as exc:  # one bad file never stops the run
            errors.append((path, f"{type(exc).__name__}: {exc}"))
            continue
        for kind, rows in part.items():
            out[kind] += rows
        done.append((path, ", ".join(f"{k} {len(v)}" for k, v in part.items() if v)))

    out["all-images"] = all_images(out)
    written = []
    for kind, rows in out.items():
        if rows:
            with open(f"{kind}.csv", "w", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerows([COLUMNS.get(kind, IMAGE_COLUMNS)] + rows)
            written.append(f"{kind}.csv ({len(rows)} rows)")

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {', '.join(args.files)}",
              f"Output      : {Path.cwd()}: {', '.join(written)}",
              "", "SUMMARY", f"  total: {len(args.files)}", f"  done this run: {len(done)}",
              "  already done (skipped): 0", "  skipped on purpose: 0", f"  errors: {len(errors)}",
              f"  links and lines in left-out.csv: {len(out['left-out'])}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("ERRORS", errors)):
        report += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(written) + f"\n{len(done)} files, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
