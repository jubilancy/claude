#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
book_posts_to_csv.py - pasted Blogger book-cover posts (markdown) -> one CSV row per image.

What it does:
- Splits the paste into posts at each "## <date>" heading.
- Writes one row per image: title, number, date, year, designer, caption,
  full-size image URL, post URL and labels. An image with no text of its own
  takes the text under the next image in the same post.
- Writes every line it does not use to a separate exclusions CSV, with why.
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
COLUMNS = ["post_title", "number", "post_date", "year", "designer", "caption",
           "image_url", "post_url", "labels"]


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


def parse(text):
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
            number = re.search(r"#(\d+)", title)
            rows.append([title, number[1] if number else "", date, year[1] if year else "",
                         designer[1].strip() if designer else "", caption, url, post_url,
                         "; ".join(labels)])
    return rows, excluded, errors


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--output", default="book-covers.csv")
    ap.add_argument("--excluded", default="book-covers-excluded.csv")
    args = ap.parse_args()

    started = datetime.now()
    done, dupes, errors, excluded, seen = [], [], [], [], set()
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
            errors += bad
            for row in rows:
                url = row[6]
                if url in seen:
                    dupes.append((url, f"repeated, in {name}"))
                    continue
                seen.add(url)
                out.writerow(row)
                done.append((url, row[0]))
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
                         ("ERRORS", errors), ("WARNINGS", [])):
        text += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            text += [f"  {item}", f"      {detail}"]
        if not items:
            text.append("  (none)")
    log.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"{len(done)} rows, {len(excluded)} excluded lines, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
