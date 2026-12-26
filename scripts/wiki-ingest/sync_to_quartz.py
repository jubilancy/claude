#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""
sync_to_quartz.py - Copy the wiki's markdown into a Quartz site's content folder.

What it does:
- Copies every PUBLISHED .md file (frontmatter `draft: false`) under --wiki into
  <site>/<content>/ (default content), keeping the folder structure. Pages with `draft: true`
  are skipped on purpose, so a public site repo never holds unpublished text. Use
  --include-drafts only for a private site repo (Quartz then hides the drafts at build time).
- Never copies log.md (the history log is not site content).
- Skips files already in the site with identical bytes BEFORE writing (use --force to rewrite).
- Optionally removes pages from the site that no longer exist in the wiki (--prune).
- Writes results-log-{timestamp}.txt in the current folder every run, with separate lists for
  written, skipped and errors, plus warnings. The log is written even if every file fails; one
  bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/sync_to_quartz.py --wiki wiki --site ../my-quartz-site
    uv run scripts/wiki-ingest/sync_to_quartz.py --wiki wiki --site ../my-quartz-site --prune
    uv run scripts/wiki-ingest/sync_to_quartz.py --wiki wiki --site ../my-quartz-site --include-drafts
    uv run scripts/wiki-ingest/sync_to_quartz.py --wiki wiki --site ../my-quartz-site --content content --force
"""

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path


DRAFT_RE = re.compile(r"^draft:\s*true\s*$", re.M)


def is_draft(path: Path) -> bool:
    m = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.S)
    return bool(m and DRAFT_RE.search(m.group(1)))


def main() -> int:
    ap = argparse.ArgumentParser(description="Copy the wiki into a Quartz site's content folder.")
    ap.add_argument("--wiki", default="wiki")
    ap.add_argument("--site", required=True, help="the Quartz site repo folder")
    ap.add_argument("--content", default="content", help="content folder inside the site (default content)")
    ap.add_argument("--prune", action="store_true", help="delete site pages that are no longer in the wiki")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--include-drafts", action="store_true", help="also copy draft: true pages (private site repos only)")
    args = ap.parse_args()

    started = datetime.now()
    wiki, dest = Path(args.wiki), Path(args.site) / args.content
    written, skipped_done, skipped_purpose, errors, warnings, files = [], [], [], [], [], []
    try:
        files = sorted(p for p in wiki.rglob("*.md"))
        for f in files:
            rel = f.relative_to(wiki)
            try:
                if rel.name == "log.md" and len(rel.parts) == 1:
                    skipped_purpose.append((str(rel), "history log, not site content"))
                    continue
                if not args.include_drafts and is_draft(f):
                    skipped_purpose.append((str(rel), "draft: true (kept out so a public site repo never holds unpublished text)"))
                    continue
                out = dest / rel
                if out.exists() and not args.force and out.read_bytes() == f.read_bytes():
                    skipped_done.append(str(rel))
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)
                written.append((str(rel), f"copied to {out}"))
            except Exception as exc:  # one bad file never stops the run
                errors.append((str(rel), f"{type(exc).__name__}: {exc}"))
        if args.prune and dest.exists():
            keep = {f.relative_to(wiki) for f in files if args.include_drafts or not is_draft(f)}
            for p in sorted(dest.rglob("*.md")):
                rel = p.relative_to(dest)
                if rel not in keep:
                    p.unlink()
                    warnings.append((str(rel), "removed from the site (no longer in the wiki)"))
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    lines = [
        "sync_to_quartz results log", f"Run started : {started.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Run finished: {finished.strftime('%Y-%m-%d %H:%M:%S')}  (duration {str(finished - started).split('.')[0]})",
        f"Input       : {args.wiki}", f"Output      : {dest}", "",
        "SUMMARY", f"  Pages found in the wiki              : {len(files)}", f"  Copied this run                      : {len(written)}",
        f"  Skipped (already identical)          : {len(skipped_done)}", f"  Skipped on purpose                   : {len(skipped_purpose)}",
        f"  Errors                               : {len(errors)}", f"  Warnings                             : {len(warnings)}", "",
        f"SUCCESSFUL: WRITTEN ({len(written)})", *([f"  {p}\n    {d}" for p, d in written] or ["  (none)"]), "",
        f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_done)})", *([f"  {p}" for p in skipped_done] or ["  (none)"]), "",
        f"SKIPPED ON PURPOSE ({len(skipped_purpose)})", *([f"  {p}\n    {d}" for p, d in skipped_purpose] or ["  (none)"]), "",
        f"ERRORS ({len(errors)})", *([f"  {p}\n    {d}" for p, d in errors] or ["  (none)"]), "",
        f"WARNINGS ({len(warnings)})", *([f"  {p}\n    {d}" for p, d in warnings] or ["  (none)"]), ""]
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    log_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"{len(written)} copied, {len(skipped_done)} already identical, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
