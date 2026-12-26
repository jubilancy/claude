#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
publish_notes.py - Flip pages between draft: true (hidden from the Quartz site) and draft: false (published).

What it does:
- Takes one or more files or folders under the wiki. Every .md file found (folders are searched
  recursively) has its frontmatter `draft:` line set to false, or back to true with --unpublish.
- Folder index.md pages and hub pages are included like any other page, so publish a whole
  folder at once and its index goes with it.
- Skips pages that already have the wanted value BEFORE writing anything.
- Skips log.md and files with no frontmatter on purpose.
- Writes results-log-{timestamp}.txt in the current folder every run, with separate lists for
  written, skipped and errors, plus warnings. The log is written even if every file fails; one
  bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/publish_notes.py wiki/culture/music                 # publish a folder
    uv run scripts/wiki-ingest/publish_notes.py wiki/culture wiki/index.md          # several paths
    uv run scripts/wiki-ingest/publish_notes.py wiki/culture/music --unpublish      # hide again
    uv run scripts/wiki-ingest/publish_notes.py wiki --all                          # every page (check privacy first)
"""

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

DRAFT_RE = re.compile(r"^draft:\s*(true|false)\s*$", re.M)


def main() -> int:
    ap = argparse.ArgumentParser(description="Set draft: false (or true) on wiki pages.")
    ap.add_argument("paths", nargs="+", help="files or folders under the wiki")
    ap.add_argument("--unpublish", action="store_true", help="set draft: true instead")
    ap.add_argument("--all", action="store_true", help="required when a path is the whole wiki folder")
    args = ap.parse_args()

    started = datetime.now()
    want = "true" if args.unpublish else "false"
    written, skipped_done, skipped_purpose, errors, warnings, files = [], [], [], [], [], []
    try:
        for raw in args.paths:
            p = Path(raw)
            if p.is_dir() and p.name == "wiki" and not args.all:
                raise SystemExit("Refusing to touch the whole wiki folder without --all.")
            files += sorted(p.rglob("*.md")) if p.is_dir() else [p]
        files = list(dict.fromkeys(files))
        for f in files:
            try:
                if f.name == "log.md":
                    skipped_purpose.append((str(f), "history log, never published"))
                    continue
                text = f.read_text(encoding="utf-8")
                m = re.match(r"---\n(.*?)\n---\n", text, re.S)
                if not m:
                    skipped_purpose.append((str(f), "no frontmatter"))
                    continue
                fm = m.group(1)
                d = DRAFT_RE.search(fm)
                if d and d.group(1) == want:
                    skipped_done.append(str(f))
                    continue
                new_fm = DRAFT_RE.sub(f"draft: {want}", fm) if d else fm + f"\ndraft: {want}"
                f.write_text(f"---\n{new_fm}\n---\n" + text[m.end():], encoding="utf-8")
                written.append((str(f), f"draft: {want}"))
                if not d:
                    warnings.append((str(f), "had no draft line; added one"))
            except Exception as exc:  # one bad file never stops the run
                errors.append((str(f), f"{type(exc).__name__}: {exc}"))
    except SystemExit as exc:
        errors.append(("(run)", str(exc)))
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    lines = [
        "publish_notes results log", f"Run started : {started.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Run finished: {finished.strftime('%Y-%m-%d %H:%M:%S')}  (duration {str(finished - started).split('.')[0]})",
        f"Input       : {', '.join(args.paths)}", "Output      : the same files, draft set to " + want, "",
        "SUMMARY", f"  Files found                          : {len(files)}", f"  Written this run                     : {len(written)}",
        f"  Skipped (already set)                : {len(skipped_done)}", f"  Skipped on purpose                   : {len(skipped_purpose)}",
        f"  Errors                               : {len(errors)}", f"  Warnings                             : {len(warnings)}", "",
        f"SUCCESSFUL: WRITTEN ({len(written)})", *([f"  {p}\n    {d}" for p, d in written] or ["  (none)"]), "",
        f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_done)})", *([f"  {p}" for p in skipped_done] or ["  (none)"]), "",
        f"SKIPPED ON PURPOSE ({len(skipped_purpose)})", *([f"  {p}\n    {d}" for p, d in skipped_purpose] or ["  (none)"]), "",
        f"ERRORS ({len(errors)})", *([f"  {p}\n    {d}" for p, d in errors] or ["  (none)"]), "",
        f"WARNINGS ({len(warnings)})", *([f"  {p}\n    {d}" for p, d in warnings] or ["  (none)"]), ""]
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    log_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"{len(written)} pages set to draft: {want}, {len(skipped_done)} already set, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
