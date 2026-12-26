#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
rawpixel_to_csv.py - copy/pasted Rawpixel search pages (.md) -> timestamped CSVs of image, link, title, license.

What it does:
- Reads every .md file in the folder (default: the folder this script sits in;
  not recursive, so earlier output-* folders are never re-read).
- Finds each broken Rawpixel image block that the copy/paste leaves behind:
      [![alt](IMAGE_URL)<blank line>](RAWPIXEL_LINK#tracking)Title
      https://www.rawpixel.com/image/...[View license](...)
  (also the one-line form from the docs) and ignores the rest of the page
  (menus, filters, footer).
- Writes one CSV per input file into a new folder output-YYYY-MM-DD_HHMMSS,
  so nothing is ever overwritten. Columns:
  source_file, image_url, rawpixel_url, title, license, license_url
  source_file is the .md file name, so you can tell which search a row came from.
- rawpixel_url has the long #eyJ... tracking fragment removed (same page);
  use --keep-fragment to keep it exactly as pasted.
- Skips an image that appears twice in the same file (kept once, logged).
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped, and errors, plus warnings.

Usage:
    uv run scripts/rawpixel/rawpixel_to_csv.py                       # every .md next to the script
    uv run scripts/rawpixel/rawpixel_to_csv.py --input-dir ~/notes   # a different folder
    uv run scripts/rawpixel/rawpixel_to_csv.py --keep-fragment       # leave the #tracking part on links
"""

import argparse
import csv
import re
import sys
from datetime import datetime
from pathlib import Path

COLUMNS = ["source_file", "image_url", "rawpixel_url", "title", "license", "license_url"]

# [![alt](image)  <any whitespace>  ](link)title-to-end-of-line
# (the link must be a rawpixel.com/image/ page, so contributor avatars are ignored)
BLOCK_RE = re.compile(
    r"\[!\[(?P<alt>(?:(?!\]\().)*)\]\((?P<image>https?://[^)\s]+)\)\s*\]\((?P<link>https?://(?:www\.)?rawpixel\.com/image/[^)\s]+)\)(?P<title>[^\n]*)",
    re.S,
)
# a markdown link whose text is a license, e.g. [View license](...) / [Free Image from public domain license](...)
LICENSE_RE = re.compile(r"\[(?P<text>[^\]\n]*licen[sc]e[^\]\n]*)\]\((?P<url>https?://[^)\s]+)\)", re.I)


def parse_file(text: str, keep_fragment: bool):
    """Return (rows, warnings, duplicates). Rows are dicts without source_file."""
    matches = list(BLOCK_RE.finditer(text))
    rows, warnings, dupes, seen = [], [], [], set()
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        tail = text[m.end():end]  # everything between this block's title and the next block
        link = m.group("link")
        if not keep_fragment:
            link = link.split("#", 1)[0]
        title = m.group("title").strip() or re.sub(r"\s+", " ", m.group("alt")).strip()
        lic = LICENSE_RE.search(tail)

        problems = []
        if not m.group("title").strip():
            problems.append("no title after the link; used the image alt text")
        if not lic:
            problems.append("no license link found")
        label = title[:70]
        for p in problems:
            warnings.append((link, f"{p} ({label})"))

        if link in seen:
            dupes.append((link, f"repeated in this file ({label})"))
            continue
        seen.add(link)
        rows.append({
            "image_url": m.group("image"),
            "rawpixel_url": link,
            "title": title,
            "license": lic.group("text").strip() if lic else "",
            "license_url": lic.group("url") if lic else "",
        })
    return rows, warnings, dupes


def write_results_log(log_path: Path, meta: dict, written, skipped_other, errors, warnings) -> None:
    lines = [
        "rawpixel_to_csv results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Input folder: {meta['input']}",
        f"Output folder: {meta['output']}",
        f".md files   : {meta['total']}",
        f"Processed   : {meta['processed']}" + ("  (run was interrupted)" if meta["interrupted"] else ""),
        "",
        "SUMMARY",
        f"  Total files                           : {meta['total']}",
        f"  Done this run (CSV written)           : {len(written)}",
        f"  Already done (skipped)                : 0  (every run writes to a new folder)",
        f"  Skipped on purpose                    : {len(skipped_other)}",
        f"  Image rows written                    : {meta['rows']}",
        f"  Errors                                : {len(errors)}",
        f"  Warnings                              : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {name}\n    -> {out}  ({n} rows)" for name, out, n in written] or ["  (none)"]

    lines += ["", f"SKIPPED ON PURPOSE: NO RAWPIXEL IMAGES FOUND, OR REPEATED IMAGES ({len(skipped_other)})"]
    lines += [f"  {name}\n    {why}" for name, why in skipped_other] or ["  (none)"]

    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {name}\n    {err}" for name, err in errors] or ["  (none)"]

    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {name}\n    {msg}" for name, msg in warnings] or ["  (none)"]
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


def main():
    default_dir = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Rawpixel copy/paste markdown -> CSV (image, link, title, license).")
    ap.add_argument("--input-dir", default=str(default_dir), help="Folder with the .md files (default: the script's folder)")
    ap.add_argument("--keep-fragment", action="store_true", help="Keep the #eyJ... tracking part of rawpixel links")
    args = ap.parse_args()

    input_dir = Path(args.input_dir).expanduser()
    if not input_dir.is_dir():
        print(f"Input folder not found: {input_dir}", file=sys.stderr)
        sys.exit(1)
    files = sorted(p for p in input_dir.glob("*.md") if p.is_file())

    started = datetime.now()
    stamp = started.strftime("%Y-%m-%d_%H%M%S")
    out_dir = input_dir / f"output-{stamp}"
    log_path = Path(f"results-log-{stamp}.txt")
    written, skipped_other, errors, warnings = [], [], [], []
    processed = total_rows = 0
    interrupted = False

    print(f"Reading {len(files)} .md file(s) in {input_dir}\n")
    try:
        for i, path in enumerate(files, 1):
            print(f"[{i}/{len(files)}] {path.name}")
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
                rows, warns, dupes = parse_file(text, args.keep_fragment)
                warnings += [(f"{path.name}: {u}", m) for u, m in warns]
                skipped_other += [(f"{path.name}: {u}", m) for u, m in dupes]
                if not rows:
                    skipped_other.append((path.name, "no Rawpixel image blocks found"))
                    print("  skip: no Rawpixel image blocks found")
                else:
                    out_dir.mkdir(exist_ok=True)
                    out_path = out_dir / f"{path.stem}.csv"
                    with out_path.open("w", encoding="utf-8-sig", newline="") as f:  # utf-8-sig: opens cleanly in Excel
                        w = csv.DictWriter(f, COLUMNS)
                        w.writeheader()
                        for r in rows:
                            w.writerow({"source_file": path.name, **r})
                    total_rows += len(rows)
                    written.append((path.name, str(out_path), len(rows)))
                    print(f"  wrote {len(rows)} rows -> {out_path}")
            except Exception as e:  # one bad file never stops the run
                print(f"  ERROR: {e}", file=sys.stderr)
                errors.append((path.name, str(e)))
            processed = i
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted. Writing results log for what was processed so far.")
    finally:
        finished = datetime.now()
        write_results_log(
            log_path,
            {
                "started": started.strftime("%Y-%m-%d %H:%M:%S"),
                "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
                "duration": str(finished - started).split(".")[0],
                "input": str(input_dir),
                "output": str(out_dir) if written else "(nothing written)",
                "total": len(files),
                "processed": processed,
                "rows": total_rows,
                "interrupted": interrupted,
            },
            written, skipped_other, errors, warnings,
        )

    print(f"\nDone: {len(written)} CSV(s), {total_rows} rows, {len(skipped_other)} skipped, {len(errors)} failed.")
    if written:
        print(f"Output folder: {out_dir}")
    print(f"Results log: {log_path}")


if __name__ == "__main__":
    main()
