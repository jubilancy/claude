#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
pins_to_csv.py - merged Pinterest pin notes (markdown) -> one CSV row per pin.

What it does:
- Reads notes made of "# pinterest-pin-<id>" sections, each with a source URL, a
  numbered title, an image and a "View pin" link.
- Splits "title | related terms" at the last " | ": the pin title goes to title,
  Pinterest's related search terms go to related_terms.
- A pin with no captured image, or only Pinterest's default picture, keeps its
  row with image_url empty and the reason in note.
- With --check, asks each image link for its headers. A dead .jpg link is swapped
  for the same image as .png, .webp or .gif if that answers, and the row's note
  says so; links still dead are listed in the log. Otherwise it makes no network
  requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/pinterest/pins_to_csv.py merged.md
    uv run scripts/pinterest/pins_to_csv.py merged.md --output pins.csv --source-name "My board.md" --check
"""

import argparse
import csv
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HEADER = ["source_file", "file_name", "collection", "title", "related_terms", "description",
          "creator", "image_url", "link", "source_page", "note"]
SECTION = re.compile(r"^# pinterest-pin-(\d+)\s*$", re.M)
END = re.compile(r"^# (?!Pinterest Pin )", re.M)
SOURCE = re.compile(r"^Source URL: <(\S+)>", re.M)
ENTRY = re.compile(r"^## \d+\. (.*?)\n\s*\n!\[(.*?)\]\((https?://\S+)\)\s*\n\s*\n\[View pin\]\((\S+?)\)",
                   re.M | re.S)
REASON = re.compile(r"^_No pins captured for this URL\._ Reason: (.*)$", re.M)


def status(url):
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "link-check"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return str(reply.status)
    except Exception as exc:  # any failure is a result, not a crash
        return str(getattr(exc, "code", type(exc).__name__))


def find_live(url):
    """Return (status, live url): the link itself, or the same image with another extension."""
    first = status(url)
    if first == "200":
        return first, url
    for ext in ("jpg", "png", "webp", "gif"):
        other = f"{url.rsplit('.', 1)[0]}.{ext}"
        if other != url and status(other) == "200":
            return "200", other
    return first, url


def parse(text, source_file, collection):
    rows, errors = [], []
    marks = list(SECTION.finditer(text))
    for mark in marks:
        end = END.search(text, mark.end())
        body = text[mark.end():end.start() if end else len(text)]
        page = SOURCE.search(body)
        page = page[1] if page else ""
        entries = ENTRY.findall(body)
        reason = REASON.search(body)
        if not entries and not reason:
            errors.append((mark[0], "section fits no known layout"))
        if not entries:
            note = f"no image captured: {reason[1].strip()}" if reason else "section not readable"
            rows.append([source_file, "", collection, "", "", "", "", "", page, page, note])
        for title, _, image, link in entries:
            title = title.strip()
            name, terms = title.rsplit(" | ", 1) if " | " in title else (title, "")
            note = ""
            if "default_open_graph" in image:
                image, note = "", "no image captured: Pinterest returned its default picture"
            rows.append([source_file, image.rsplit("/", 1)[-1], collection, name, terms, "", "",
                         image, link, page, note])
    return rows, errors


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("file")
    ap.add_argument("--output", default="pins.csv")
    ap.add_argument("--source-name", help="value for source_file (default: the file's name)")
    ap.add_argument("--check", action="store_true", help="check that each image link answers")
    args = ap.parse_args()

    started = datetime.now()
    rows, errors, bad, fixed = [], [], [], []
    try:
        text = Path(args.file).read_text(encoding="utf-8-sig")
        heading = re.match(r"# index → (.+)", text)
        name = args.source_name or Path(args.file).name
        rows, errors = parse(text, name, heading[1].strip() if heading else Path(name).stem)
    except (OSError, UnicodeError) as exc:
        errors.append((args.file, str(exc)))
    if args.check:
        with_image = [r for r in rows if r[7]]
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(find_live, [r[7] for r in with_image]))
        for row, (code, live) in zip(with_image, results):
            if code != "200":
                bad.append((row[7], f"answered {code}"))
            elif live != row[7]:
                fixed.append((row[7], f"now {live}"))
                old, new = row[7].rsplit(".", 1)[-1], live.rsplit(".", 1)[-1]
                row[1], row[7] = live.rsplit("/", 1)[-1], live
                row[10] = f"image link changed from .{old} to .{new}; the .{old} link was dead"

    with open(args.output, "w", newline="", encoding="utf-8-sig") as fh:  # BOM: Excel reads accents
        out = csv.writer(fh)
        out.writerow(HEADER)
        out.writerows(rows)

    finished = datetime.now()
    done = [(r[9], r[3]) for r in rows if r[7]]
    empty = [(r[9], r[10]) for r in rows if not r[7]]
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    report = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
              f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
              f"Input       : {args.file}", f"Output      : {Path(args.output).resolve()}",
              "", "SUMMARY", f"  total: {len(rows)}", f"  done this run: {len(done)}",
              "  already done (skipped): 0", f"  written without an image: {len(empty)}",
              "  skipped on purpose: 0", f"  errors: {len(errors)}"]
    for heading, items in (("SUCCESSFUL: WRITTEN", done), ("WRITTEN WITHOUT AN IMAGE", empty),
                           ("IMAGE LINK FIXED: extension changed", fixed), ("ERRORS", errors), ("WARNINGS: image link did not answer 200", bad)):
        report += ["", f"{heading} ({len(items)})"]
        for item, detail in items:
            report += [f"  {item}", f"      {detail}"]
        if not items:
            report.append("  (none)")
    log.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"{len(rows)} pins, {len(empty)} without an image, {len(fixed)} links fixed, {len(bad)} bad links, "
          f"{len(errors)} errors\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
