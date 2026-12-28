#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
links_to_csv.py - Turn link-list page dumps (Markdown) into one master CSV.

What it does:
- Reads the files named in an assignments table (the rows whose slug is CSV), or the
  files you pass with --files, and writes ONE CSV with a row per link:
  title, url, tag, file, info.
    title : the link text
    url   : the link target
    tag   : the nearest heading above the link (a "# Backblaze" style title), or the
            file's own title when no heading precedes it, or empty
    file  : the source file's path relative to the raw folder
    info  : everything else on that link's line (the excerpt after the link), plus any
            lines that are not links, so no text from the file is lost
- A frontmatter block at the top of a file becomes one row with the block as info; its title
  and tags are used as the tag for links that have no heading above them.
- Handles bullets (-, *, +), numbered lines (1.), tab-separated excerpts and several
  links on one line (extra links go to info as written).
- Skips files already in the output CSV (their `file` value is present) BEFORE parsing,
  unless --force. Existing rows are kept; new rows are appended.
- Writes results-log-{timestamp}.txt in the current folder every run, with separate
  lists for written, skipped and errors, plus warnings. The log is written even if every
  file fails; one bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/links_to_csv.py --assign topics/batch2-assignments.tsv --raw raw --output data/links-master.csv
    uv run scripts/wiki-ingest/links_to_csv.py --files raw/a.md raw/b.md --output links.csv
    uv run scripts/wiki-ingest/links_to_csv.py --assign topics/batch2-assignments.tsv --force
"""

import argparse
import csv
import re
import sys
from datetime import datetime
from pathlib import Path

COLUMNS = ["title", "url", "tag", "file", "info"]
LINK_RE = re.compile(r"\[((?:[^\[\]]|\[[^\]]*\])*)\]\(((?:[^()\s]|\([^()]*\))+)(?:\s+\"[^\"]*\")?\)")
LEAD_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])?\s*")
HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")


def parse_file(path: Path, rel: str):
    """Yield row dicts for one file."""
    rows, tag, current = [], "", None
    first_title, heading_line, heading_used = "", "", True
    text = path.read_text(encoding="utf-8")
    fm = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if fm:
        # Frontmatter becomes one info-only row; its title and tags label the links below.
        block = fm.group(1)
        title = re.search(r"^title:\s*(.+)$", block, re.M)
        tags = re.findall(r"^\s*-\s+(.+)$", block, re.M) or re.findall(r"^tags:\s*(.+)$", block, re.M)
        first_title = ", ".join(t.strip() for t in tags) or (title.group(1).strip().strip("\"'") if title else "")
        rows.append({"title": title.group(1).strip().strip("\"'") if title else "", "url": "", "tag": first_title,
                     "file": rel, "info": "---\n" + block + "\n---"})
        text = text[fm.end():]
    for line in text.splitlines():
        if not line.strip():
            continue
        m = HEADING_RE.match(line)
        if m:
            if heading_line and not heading_used:
                # the previous heading had no link under it: keep its text
                rows.append({"title": "", "url": "", "tag": tag, "file": rel, "info": heading_line})
            tag = m.group(2).strip()
            heading_line, heading_used = line.strip(), False
            if not first_title:
                first_title = tag
            current = None
            continue
        heading_used = True
        body = LEAD_RE.sub("", line, count=1)
        link = LINK_RE.match(body)
        if link:
            rest = body[link.end():]
            rest = re.sub(r"^\s*(?::|\t|\s-\s)\s*", "", rest)  # separator before the excerpt
            current = {"title": link.group(1).strip(), "url": link.group(2), "tag": tag or first_title,
                       "file": rel, "info": rest.strip()}
            rows.append(current)
        elif current is not None:
            current["info"] = (current["info"] + "\n" + line.strip()).strip()
        else:
            rows.append({"title": "", "url": "", "tag": tag or first_title, "file": rel, "info": line.strip()})
    if heading_line and not heading_used:
        rows.append({"title": "", "url": "", "tag": tag, "file": rel, "info": heading_line})
    return rows


def write_results_log(log_path, meta, written, skipped, errors, warnings):
    lines = [
        "links_to_csv results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Input       : {meta['input']}",
        f"Output file : {meta['output']}",
        f"Force mode  : {meta['force']}",
        "",
        "SUMMARY",
        f"  Files total                          : {meta['total']}",
        f"  Files done this run                  : {len(written)}  ({meta['rows']} rows)",
        f"  Skipped (already in output)          : {len(skipped)}",
        "  Skipped on purpose                   : 0",
        f"  Errors                               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
        *([f"  {p}\n    {d}" for p, d in written] or ["  (none)"]),
        "",
        f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped)})",
        *([f"  {p}" for p in skipped] or ["  (none)"]),
        "",
        "SKIPPED ON PURPOSE (0)",
        "  (none)",
        "",
        f"ERRORS ({len(errors)})",
        *([f"  {p}\n    {e}" for p, e in errors] or ["  (none)"]),
        "",
        f"WARNINGS ({len(warnings)})",
        *([f"  {p}\n    {w}" for p, w in warnings] or ["  (none)"]),
        "",
    ]
    log_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Make a master CSV from link-list page dumps.")
    ap.add_argument("--assign", help="assignments table; every file whose slug is CSV is used")
    ap.add_argument("--dedupe", help="duplicates.csv, same as compile_notes.py (redundant copies are skipped)")
    ap.add_argument("--new", nargs="+", default=["llm-raw-1", "llm-raw-3"])
    ap.add_argument("--files", nargs="*", default=[], help="files to convert, paths relative to --raw")
    ap.add_argument("--raw", default="raw")
    ap.add_argument("--output", default="data/links-master.csv")
    ap.add_argument("--force", action="store_true", help="redo files already in the output")
    args = ap.parse_args()

    started = datetime.now()
    raw, out = Path(args.raw), Path(args.output)
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    written, skipped, errors, warnings, total, new_rows = [], [], [], [], 0, 0
    files = list(args.files)
    try:
        if args.assign:
            import wiki_assign
            rules = wiki_assign.load_rules(args.assign)
            redundant = wiki_assign.load_redundant(args.dedupe, args.new) if args.dedupe else {}
            files += wiki_assign.expand(raw, rules, redundant, args.new)["csv"]
        files = sorted(dict.fromkeys(files))
        total = len(files)
        existing = []
        if out.exists():
            with out.open(newline="", encoding="utf-8") as f:
                existing = list(csv.DictReader(f))
        done = {r["file"] for r in existing}
        if args.force:
            existing = [r for r in existing if r["file"] not in set(files)]
            done = {r["file"] for r in existing}
        rows = list(existing)
        for rel in files:
            try:
                if rel in done:
                    skipped.append(rel)
                    continue
                got = parse_file(raw / rel, rel)
                rows += got
                new_rows += len(got)
                written.append((rel, f"{len(got)} rows, {sum(1 for r in got if r['url'])} with a URL"))
                if not any(r["url"] for r in got):
                    warnings.append((rel, "no links found; text kept in the info column"))
            except Exception as exc:  # one bad file never stops the run
                errors.append((rel, f"{type(exc).__name__}: {exc}"))
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(rows)
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))

    finished = datetime.now()
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
            "duration": str(finished - started).split(".")[0], "input": args.assign or ", ".join(args.files),
            "output": str(out), "force": args.force, "total": total, "rows": new_rows}
    write_results_log(log_path, meta, written, skipped, errors, warnings)
    print(f"{len(written)} files converted ({new_rows} rows), {len(skipped)} skipped, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
