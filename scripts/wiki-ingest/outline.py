#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
outline.py - Write a titles-and-headings outline of a notes folder, grouped by source set.

What it does:
- Reads the inventory.csv written by inventory.py (so it uses the same source sets)
  and, for each text file, records its title (first heading, frontmatter title, or
  file name), word count and up to --max-headings headings.
- Writes one Markdown outline (default outline.md in --output) used to propose a
  topic list before any notes are written. The input folder is only read.
- Rebuilds the whole outline every run (it is fast), so nothing is skipped as
  "already done" and the results log reports that count as 0.
- Skips non-text files and empty files on purpose (listed in the log).
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped and errors, plus warnings. The log is
  written even if every file fails; one bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/outline.py                       # ./raw + ./inventory/inventory.csv -> ./inventory/outline.md
    uv run scripts/wiki-ingest/outline.py --input raw --inventory inventory/inventory.csv --output inventory
    uv run scripts/wiki-ingest/outline.py --max-headings 12
"""

import argparse
import csv
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def title_and_headings(text: str, fallback: str, limit: int):
    fm = re.match(r"---\n(.*?)\n---\n", text, re.S)
    fm_title = None
    if fm:
        m = re.search(r"^title:\s*(.+)$", fm.group(1), re.M)
        fm_title = m.group(1).strip().strip("\"'") if m else None
    heads = [h.strip() for h in re.findall(r"^#{1,3}\s+(.+)$", text, re.M)]
    title = heads[0] if heads else (fm_title or fallback)
    return title, heads[1:limit + 1]


def write_results_log(log_path, meta, written, skipped_purpose, errors, warnings):
    lines = [
        "outline results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Input folder: {meta['input']}",
        f"Inventory   : {meta['inventory']}",
        f"Output file : {meta['output']}",
        "",
        "SUMMARY",
        f"  Files in inventory                   : {meta['total']}",
        f"  Written to outline                   : {len(written)}",
        "  Skipped (already in output)          : 0 (outline is rebuilt each run)",
        f"  Skipped on purpose                   : {len(skipped_purpose)}",
        f"  Errors                               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {p}\n    {d}" for p, d in written] or ["  (none)"]
    lines += ["", "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT (0)", "  (none)"]
    lines += ["", f"SKIPPED ON PURPOSE: NON-TEXT OR EMPTY FILES ({len(skipped_purpose)})"]
    lines += [f"  {p}\n    {w}" for p, w in skipped_purpose] or ["  (none)"]
    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {p}\n    {e}" for p, e in errors] or ["  (none)"]
    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {p}\n    {w}" for p, w in warnings] or ["  (none)"]
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Write a titles-and-headings outline of a notes folder.")
    ap.add_argument("--input", default="raw", help="notes folder (default ./raw)")
    ap.add_argument("--inventory", default="inventory/inventory.csv", help="inventory.csv from inventory.py")
    ap.add_argument("--output", default="inventory", help="folder for outline.md (default ./inventory)")
    ap.add_argument("--max-headings", type=int, default=8, help="headings listed per file (default 8)")
    args = ap.parse_args()

    started = datetime.now()
    root, out = Path(args.input), Path(args.output)
    out_file = out / "outline.md"
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    written, skipped_purpose, errors, warnings, total = [], [], [], [], 0
    by_set = defaultdict(list)

    try:
        out.mkdir(parents=True, exist_ok=True)
        with open(args.inventory, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        total = len(rows)
        for r in rows:
            p = r["path"]
            try:
                if r["text"] != "1":
                    skipped_purpose.append((p, "not a text file"))
                    continue
                if int(r["bytes"]) == 0:
                    skipped_purpose.append((p, "empty file"))
                    continue
                text = (root / p).read_text(encoding="utf-8")
                title, heads = title_and_headings(text, Path(p).stem, args.max_headings)
                by_set[r["set"]].append((p, title, r["words"], heads))
                written.append((p, title))
                if int(r["words"] or 0) < 10:
                    warnings.append((p, f"very short ({r['words']} words)"))
            except Exception as exc:  # one bad file never stops the run
                errors.append((p, f"{type(exc).__name__}: {exc}"))

        md = ["# Outline of raw notes", "", "Titles and headings per source set. Words in parentheses.", ""]
        for s in sorted(by_set):
            md += [f"## {s} ({len(by_set[s])} files)", ""]
            for p, title, words, heads in sorted(by_set[s]):
                md.append(f"- `{p}` ({words}): {title}")
                if heads:
                    md.append("  - " + " | ".join(heads))
            md.append("")
        out_file.write_text("\n".join(md), encoding="utf-8")
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))
    finally:
        finished = datetime.now()
        meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
                "duration": str(finished - started).split(".")[0], "input": str(root),
                "inventory": args.inventory, "output": str(out_file), "total": total}
        write_results_log(log_path, meta, written, skipped_purpose, errors, warnings)
        print(f"Outlined {len(written)} files, skipped {len(skipped_purpose)}, {len(errors)} errors")
        print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
