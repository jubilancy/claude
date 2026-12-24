#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
book_posts_to_csv.py - pasted book-cover pages (markdown) -> one CSV row per cover.

What it does:
- Reads three layouts: Montague Projects Blog posts (Blogger), the Existential
  Ennui jacket gallery, and a list post with "_**Title**_" then "Author Year
  Publisher" under each image (activemaas).
- Writes one row per image: book title, author, artist, publisher, year,
  caption, image URL, source URL, source title, post date and labels.
- Writes what it does not use to a separate exclusions CSV, with why, including
  images already seen.
- Makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/blogger/book_posts_to_csv.py paste.md
    uv run scripts/blogger/book_posts_to_csv.py a.md b.md --output covers.csv --excluded left-out.csv
"""

import argparse
import csv
import re
from datetime import datetime
from pathlib import Path

IMAGE = re.compile(r"\[!\[[^\]]*\]\([^)\s]+\)\]\((\S+?)\)")
PERMALINK = re.compile(r'\((\S+) "permanent link"\)')
LABEL = re.compile(r"\[([^\]]+)\]\([^)]*/search/label/[^)]*\)")
ANY_IMAGE = re.compile(r"(?:\[)?!\[[^\]]*\]\(([^)\s]+)\)(?:\]\((\S+?)\))?")
LINK = re.compile(r"\[((?:[^\[\]]|\[[^\]]*\])*)\]\([^)]*\)")
JACKET = re.compile(r"^(?:(.*) by (.+?)|(.*?)) \(([^()]*?),? ((?:18|19|20)\d\d)\)")
SWAPPED = ("Michael Moorcock", "Edgar Rice Burroughs")
COLUMNS = ["book_title", "author", "artist", "publisher", "year", "caption",
           "image_url", "source_url", "source_title", "post_date", "labels"]


def why_excluded(line):
    if "blog-bar" in line:
        return "blog header banner"
    if line.startswith("Posted by"):
        return "author and time line (post URL kept)"
    if "No comments" in line or "Post a Comment" in line:
        return "comment link"
    if line.startswith("── page"):
        return "page marker"
    return "not part of a post"


def parse_montague(text):
    rows, excluded, errors = [], [], []
    for block in re.split(r"(?m)^(?=## )", text):
        lines = [x.strip() for x in block.splitlines() if x.strip()]
        if not block.startswith("## "):
            excluded += [(x, why_excluded(x)) for x in lines]
            continue
        date, title, images, post_url, labels = lines[0][3:].strip(), "", [], "", []
        closed = False
        for line in lines[1:]:
            found = IMAGE.search(line)
            if line.startswith("### "):
                title = line[4:].strip()
            elif line.startswith("Posted by"):
                link = PERMALINK.search(line)
                post_url, closed = (link[1] if link else ""), True
                excluded.append((line, why_excluded(line)))
            elif line.startswith("Labels:"):
                labels = LABEL.findall(line)
            elif found:
                images.append([found[1], []])
            elif images and not closed:
                images[-1][1].append(line)
            else:
                excluded.append((line, why_excluded(line)))
        if not images:
            errors.append((f"{date} {title}", "no image found in post"))
        for i, (url, notes) in enumerate(images):
            notes = notes or next((n for _, n in images[i + 1:] if n), [])
            caption = " / ".join(notes)
            year = re.match(r"©?\s*((?:18|19|20)\d\d)\b", caption)
            designer = re.search(r"Design:\s*(.+)", caption)
            rows.append(["", "", designer[1].strip() if designer else "", "",
                         year[1] if year else "", caption, url, post_url, title, date,
                         "; ".join(labels)])
    return rows, excluded, errors


def plain(line):
    """Markdown line without links, emphasis or stray brackets."""
    while LINK.search(line):
        line = LINK.sub(r"\1", line)
    return re.sub(r"[*_\[\]]", "", line).replace("\xa0", " ").strip()


def front_matter(text, key):
    found = re.search(rf'(?m)^{key}:\s*"?(.*?)"?\s*$', text)
    return found[1] if found else ""


def parse_gallery(text):
    """Designer headings, then image + "Title by Author (Publisher, Year)"."""
    rows, excluded, errors = [], [], []
    source, page = front_matter(text, "source"), front_matter(text, "title")
    artist, images, inside = "", [], False

    def flush():
        # a group is side-by-side images followed by their caption lines
        groups = []
        for url, notes in images:
            if not groups or groups[-1][1]:
                groups.append([[], []])
            groups[-1][0].append(url)
            groups[-1][1] += notes
        for g, (urls, notes) in enumerate(groups):
            notes = notes or next((n for _, n in groups[g + 1:] if n), [])
            paired = len(urls) > 1 and sum(bool(JACKET.match(n)) for n in notes) == len(urls)
            for i, url in enumerate(urls):
                caption = [n for n in notes if JACKET.match(n)][i] if paired else " ".join(notes)
                found = JACKET.match(caption)
                title = author = publisher = year = ""
                if found:
                    title = found[1] or found[3]
                    author, publisher, year = found[2] or "", found[4], found[5]
                if not found or sum(bool(JACKET.match(n)) for n in notes) > 1 and not paired:
                    errors.append((url, f"check this caption: {caption or '(none)'}"))
                rows.append([title, author, artist, publisher, year, caption, url, source, page, "", ""])
        images.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if "[Email This]" in line or "Email Page" in line or "comments:" in line:
            flush()
            inside = False
        if line.startswith("## ") and (inside or "Eric Ayers" in line):
            flush()
            inside, artist = True, plain(line[3:])
            continue
        if not line or set(line) <= {".", " "}:
            continue
        found = list(ANY_IMAGE.finditer(line)) if inside else []
        found = [m for m in found if "/img/icon" not in m[1]]
        if found:
            images.extend([m[2] or m[1], []] for m in found)
        text_left = plain(ANY_IMAGE.sub("", line)) if inside else ""
        if inside and images and text_left:
            images[-1][1].append(text_left)
        elif not (inside and found):
            excluded.append((line, "outside the gallery (menu, intro, comments or sidebar)"))
    flush()
    return rows, excluded, errors


def parse_list(text):
    """Image, then _**Title**_, then "Author Year Publisher", then description."""
    rows, excluded, errors = [], [], []
    source, page = front_matter(text, "source"), front_matter(text, "title")
    artist = re.search(r"covers by (.+)", page)
    blocks = re.split(r"(?m)^!\[\]\(", re.sub(r"\\+n", "\n", text))
    excluded += [(x.strip(), "introduction before the first cover")
                 for x in blocks[0].splitlines() if x.strip() and x.strip() != "* * *"]
    for block in blocks[1:]:
        url, _, rest = block.partition(")")
        body, _, after = rest.partition("* * *")
        lines = [x.strip() for x in body.splitlines() if x.strip()]
        excluded += [(x.strip(), "closing note") for x in after.splitlines()
                     if x.strip() not in ("", "* * *", '",')]
        title = plain(lines[0]) if lines else ""
        credit = re.match(r"(.+?) ((?:18|19|20)\d\d) (.+)", plain(lines[1])) if len(lines) > 1 else None
        if not credit:
            errors.append((url, "no 'Author Year Publisher' line"))
            author, year, publisher, rest_lines = "", "", "", lines[1:]
        else:
            author, year, publisher, rest_lines = credit[1], credit[2], credit[3], lines[2:]
            # two entries on the source page have the author in the title line
            if title in SWAPPED:
                title, author = author, title
        rows.append([title, author, artist[1].replace("\xa0", " ") if artist else "", publisher, year,
                     " ".join(rest_lines), url, source, page, "", ""])
    return rows, excluded, errors


def parse(text):
    if "montagueprojectsblog" in text:
        return parse_montague(text)
    if "Beautiful British Book Jacket" in text:
        return parse_gallery(text)
    return parse_list(text)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--output", default="book-covers.csv")
    ap.add_argument("--excluded", default="book-covers-excluded.csv")
    args = ap.parse_args()

    started = datetime.now()
    done, dupes, errors, warnings, excluded, seen = [], [], [], [], [], set()
    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(COLUMNS)
        for name in args.files:
            try:
                rows, left, bad = parse(Path(name).read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError) as exc:  # one bad file never stops the run
                errors.append((name, str(exc)))
                continue
            excluded += left
            warnings += bad
            for row in rows:
                url = row[6]
                if url in seen:
                    dupes.append((url, f"repeated, in {name}"))
                    excluded.append((url, f"image already listed, repeated in {Path(name).name}"))
                    continue
                seen.add(url)
                out.writerow(row)
                done.append((url, row[0] or row[8]))
    with open(args.excluded, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["excluded_text", "reason"])
        out.writerows(excluded)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    text = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
            f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
            f"Input       : {', '.join(args.files)}",
            f"Output      : {Path(args.output).resolve()}, {Path(args.excluded).resolve()}",
            "", "SUMMARY", f"  total: {len(done) + len(dupes)}", f"  done this run: {len(done)}",
            "  already done (skipped): 0", f"  skipped on purpose: {len(dupes)}",
            f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("SKIPPED ON PURPOSE: repeated image", dupes),
                         ("ERRORS", errors), ("WARNINGS", warnings)):
        text += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            text += [f"  {item}", f"      {detail}"]
        if not items:
            text.append("  (none)")
    log.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"{len(done)} rows, {len(excluded)} excluded lines, {len(dupes)} repeats, {len(warnings)} warnings, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
