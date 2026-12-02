#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
set_aside.py - Copy generated and template files into a separate folder so they can be reviewed later.

What it does:
- Reads a list file with one entry per line: `path | reason` (blank lines and
  lines starting with # are ignored). Paths are relative to the raw folder.
- COPIES each file into --dest (default ./excluded-files), keeping its relative
  path, and leaves the original in raw/ untouched (raw/ is never edited).
- Skips files already copied with identical bytes BEFORE copying (--force
  copies again).
- Writes one exclusions file (exclusions/<timestamp>-set-aside.md) listing every
  file, its reason and where the copy is.
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped and errors, plus warnings. The log is
  written even if every file fails; one bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/set_aside.py topics/set-aside.txt
    uv run scripts/wiki-ingest/set_aside.py topics/set-aside.txt --raw raw --dest excluded-files --exclusions exclusions
    uv run scripts/wiki-ingest/set_aside.py topics/set-aside.txt --force
"""

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(description="Copy generated and template files aside.")
    ap.add_argument("listfile", help="text file: path | reason")
    ap.add_argument("--raw", default="raw")
    ap.add_argument("--dest", default="excluded-files")
    ap.add_argument("--exclusions", default="exclusions")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    started = datetime.now()
    stamp = started.strftime("%Y-%m-%d_%H%M%S")
    raw, dest, excl = Path(args.raw), Path(args.dest), Path(args.exclusions)
    log_path = Path(f"results-log-{stamp}.txt")
    written, skipped_done, errors, warnings, entries, total = [], [], [], [], [], 0

    try:
        for line in Path(args.listfile).read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            path, _, reason = (x.strip() for x in line.partition("|"))
            total += 1
            try:
                src, out = raw / path, dest / path
                if not reason:
                    warnings.append((path, "no reason given"))
                if out.exists() and not args.force and out.read_bytes() == src.read_bytes():
                    skipped_done.append(path)
                else:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, out)
                    written.append((path, f"copied to {out}"))
                entries.append((path, reason, str(out)))
            except Exception as exc:  # one bad file never stops the run
                errors.append((path, f"{type(exc).__name__}: {exc}"))
        if entries:
            excl.mkdir(parents=True, exist_ok=True)
            lines = [f"# Exclusions: generated and template files set aside, run {stamp}", "",
                     f"Originals stay in `{raw}/`. Copies are in `{dest}/` for later review.", "",
                     f"## Files ({len(entries)})", ""]
            for path, reason, out in entries:
                lines += [f"- `{path}`", f"  - Reason: {reason}", f"  - Copy: `{out}`"]
            (excl / f"{stamp}-set-aside.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))

    finished = datetime.now()
    out_lines = [
        "set_aside results log",
        f"Run started : {started.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Run finished: {finished.strftime('%Y-%m-%d %H:%M:%S')}  (duration {str(finished - started).split('.')[0]})",
        f"Input list  : {args.listfile}",
        f"Raw folder  : {raw}",
        f"Output      : {dest} (copies), {excl} (exclusions file)",
        f"Force mode  : {args.force}",
        "",
        "SUMMARY",
        f"  Listed                               : {total}",
        f"  Copied this run                      : {len(written)}",
        f"  Skipped (already in output)          : {len(skipped_done)}",
        "  Skipped on purpose                   : 0",
        f"  Errors                               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
        *([f"  {p}\n    {d}" for p, d in written] or ["  (none)"]),
        "",
        f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_done)})",
        *([f"  {p}" for p in skipped_done] or ["  (none)"]),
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
    log_path.write_text("\n".join(out_lines), encoding="utf-8")
    print(f"Copied {len(written)}, skipped {len(skipped_done)} done, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
