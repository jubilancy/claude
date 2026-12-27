#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
wrap_liquid.py - Stop Jekyll (GitHub Pages) reading {{ }} and {% %} in Markdown as Liquid.

Wraps each .md file that contains Liquid-like syntax in raw tags hidden inside
HTML comments, so GitHub's own Markdown view looks unchanged. A leading "# "
heading stays above the tag so Pages can still use it as the page title.
Files already wrapped are skipped. Every run writes results-log-{timestamp}.txt
in the current folder.

Usage:
    uv run scripts/jekyll/wrap_liquid.py path/to/repo
"""

import re
import sys
from datetime import datetime
from pathlib import Path

OPEN = "<!-- {% raw %} -->\n"
CLOSE = "<!-- {% endraw %} -->\n"
LIQUID = re.compile(r"\{\{|\{%")
RAW_TAG = re.compile(r"\{%-?\s*(end)?raw\s*-?%\}")


def wrap(text):
    head = ""
    first, sep, rest = text.partition("\n")
    if first.startswith("# ") and not LIQUID.search(first):
        head, text = first + sep, rest
    if not text.endswith("\n"):
        text += "\n"
    return head + OPEN + text + CLOSE


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        sys.exit("Usage: uv run scripts/jekyll/wrap_liquid.py path/to/repo")
    root = Path(sys.argv[1]).resolve()
    start = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt").resolve()
    files = sorted(p for p in root.rglob("*.md")
                   if not any(x.startswith((".", "_")) for x in p.relative_to(root).parts))
    written, done, skipped, errors = [], [], [], []
    for path in files:
        name = str(path.relative_to(root))
        try:
            text = path.read_bytes().decode("utf-8")
            if OPEN.strip() in text:
                done.append((name, "raw wrapper present"))
            elif not LIQUID.search(text):
                skipped.append((name, "no Liquid syntax"))
            elif RAW_TAG.search(text) or text.startswith("---"):
                errors.append((name, "has its own raw tags or front matter; wrap by hand"))
            else:
                path.write_bytes(wrap(text).encode("utf-8"))
                written.append((name, "wrapped"))
        except Exception as e:  # one bad file never stops the run
            errors.append((name, repr(e)))
    end = datetime.now()
    out = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
           f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).total_seconds():.1f}s)",
           f"Input : {root}", f"Output: {root} (edited in place)", "",
           "SUMMARY", f"total: {len(files)}", f"done this run: {len(written)}",
           f"already done (skipped): {len(done)}", f"skipped on purpose: {len(skipped)}",
           f"errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", written),
                         ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", done),
                         ("SKIPPED ON PURPOSE: no Liquid syntax", skipped),
                         ("ERRORS", errors), ("WARNINGS", [])):
        out += ["", f"{title} ({len(items)})"]
        out += [f"{n}\n    {d}" for n, d in items] or ["(none)"]
    log.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrapped {len(written)}, errors {len(errors)}. Log: {log}")


if __name__ == "__main__":
    main()
