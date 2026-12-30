#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
source_headers_to_csv.py - frontmatter and intro text of saved markdown pages -> source-info.csv.

What it does:
- One row per frontmatter property (file, field, value).
- One row per "**Field**: value" line at the top (Project Gutenberg pages have these).
- "heading": the first heading, unless it only repeats the title.
- "description_text": the intro prose before the first image, table or entry; on a page
  with no prose, the lines of its title page.
- Firecrawl batch .json files: title, description, keywords, language, addresses and first
  heading from each page's metadata; a value shared by several pages is listed once.
- Makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/tumblr/source_headers_to_csv.py page.md another.md
"""

import argparse
import csv
import json
import re
from datetime import datetime
from pathlib import Path


def header(text):
    rows = []
    front = re.match(r"\s*---\n(.*?)\n---\n", text, re.S)
    if front:
        key, items = "", {}
        for line in front[1].splitlines():
            found = re.match(r"(\w[\w -]*):\s*(.*)", line)
            if found:
                key = found[1]
                items[key] = [found[2].strip().strip('"')]
            elif key and line.strip():
                items[key].append(line.strip().lstrip("- ").strip('"'))
        rows = [(k, "; ".join(filter(None, v))) for k, v in items.items() if any(v)]
        text = text[front.end():]

    heading, prose, top = "", [], []
    for line in (x.strip() for x in text.splitlines()):
        field = re.match(r"\*\*([^*]+)\*\*:\s*(.+)", line)
        shown = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
        if line.startswith("#"):
            if prose or (top and heading):
                break
            if line.strip("# ") != "Untitled":
                heading = heading or line.lstrip("# ")
        elif field and not prose:
            rows.append((field[1].lower(), re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", field[2])))
        elif line.startswith(("|", "[Illustration", "**[Illustration")):
            break
        elif line.startswith(("[D-", "- ", "](")) or "![" in line or line == "[":
            if prose or rows or (heading and not top):
                break
        elif re.fullmatch(r"(\[[^\]]*\]\([^)]*\)[;, ]*)+|slide \d+.*", line):  # nothing but links, or a page counter
            continue
        elif line:
            top.append(shown.strip("*_ "))
            if len(line) > 80 and shown.strip() and not line.startswith("http"):
                prose.append(shown)

    if heading and heading not in (v for k, v in rows if k == "title"):
        rows.append(("heading", heading))
    intro = "\n\n".join(prose) or ("" if rows[1:] else "\n".join(filter(None, top)))
    if intro:
        rows.append(("description_text", intro))
    return rows


def scraped_header(text):
    rows = []
    for page in json.loads(text):
        meta = page["metadata"]
        found = [("title", meta.get("title")), ("source", meta.get("sourceURL")),
                 ("description", meta.get("description")), ("keywords", meta.get("keywords")),
                 ("language", meta.get("language")),
                 ("heading", next((h["text"] for h in meta.get("headings", [])), ""))]
        rows += [x for x in found if x[1] and x not in rows]
    return sorted(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    args = ap.parse_args()

    started = datetime.now()
    rows, done, empty, errors = [], [], [], []
    for name in args.files:
        try:
            text = Path(name).read_text(encoding="utf-8-sig")
            found = scraped_header(text) if name.lower().endswith(".json") else header(text)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError) as exc:  # one bad file never stops the run
            errors.append((name, str(exc)))
            continue
        if not found:
            empty.append((name, "no frontmatter, heading or intro"))
            continue
        short = re.sub(r"^[0-9a-f]{8}-", "", Path(name).name)
        rows += [(short, k, v) for k, v in found]
        done.append((name, ", ".join(k for k, _ in found)))

    out_path = Path("source-info.csv")
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["file", "field", "value"])
        out.writerows(rows)

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {', '.join(args.files)}",
              f"Output      : {out_path.resolve()}",
              "", "SUMMARY", f"  total: {len(args.files)}", f"  done this run: {len(done)}",
              "  already done (skipped): 0", f"  skipped on purpose: {len(empty)}",
              f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("SKIPPED ON PURPOSE: nothing at the top", empty),
                         ("ERRORS", errors)):
        report += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"{len(done)} files, {len(rows)} rows, {len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
