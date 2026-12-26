#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
decode_image_urls.py - images.rawpixel.com URLs in any text file -> CSV with base64 path parts decoded.

What it does:
- Finds every images.rawpixel.com URL in the input files (.md, .csv, .txt).
- Decodes each path part that is base64 for readable text; other parts stay as
  they are. A file extension on a part is kept after the decoded text.
- Writes image_url,decoded_url,note (note says which parts were decoded).
- Makes no network requests.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/rawpixel/decode_image_urls.py pasted.md
    uv run scripts/rawpixel/decode_image_urls.py a.md b.csv --output decoded.csv
"""

import argparse
import base64
import csv
import re
import urllib.parse as up
from datetime import datetime
from pathlib import Path

URL_RE = re.compile(r"https?://images\.rawpixel\.com/[^\s\"'<>()\[\],]+")


def decode_part(part):
    """Return (decoded text, extension) if the path part is base64 text, else None."""
    stem, dot, ext = up.unquote(part).partition(".")
    if len(stem) < 12:  # short words like "image_800" are not base64
        return None
    try:
        text = base64.b64decode(stem + "=" * (-len(stem) % 4), altchars=b"-_", validate=True).decode("utf-8")
    except ValueError:
        return None
    return (text, dot + ext) if text.isprintable() else None


def decode_url(url):
    pieces = up.urlsplit(url)
    parts, notes = [], []
    for i, part in enumerate(pieces.path.split("/")):
        found = decode_part(part)
        if found:
            text, ext = found
            # the decoded path often already ends with the same extension
            parts.append(text if text.lower().endswith(ext.lower()) else text + ext)
            notes.append(f"part {i} decoded")
        else:
            parts.append(part)
    decoded = up.urlunsplit(pieces._replace(path="/".join(parts)))
    return decoded, "; ".join(notes) or "no base64 found"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--output", default="decoded-urls.csv")
    args = ap.parse_args()

    started = datetime.now()
    done, dupes, errors, seen = [], [], [], set()
    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["image_url", "decoded_url", "note"])
        for name in args.files:
            try:
                text = Path(name).read_text(encoding="utf-8-sig", errors="replace")
                for url in URL_RE.findall(text):
                    if url in seen:
                        dupes.append((url, f"repeated, in {name}"))
                        continue
                    seen.add(url)
                    decoded, note = decode_url(url)
                    out.writerow([url, decoded, note])
                    done.append((url, note))
            except OSError as exc:  # one bad file never stops the run
                errors.append((name, str(exc)))

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    text = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
            f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
            f"Input       : {', '.join(args.files)}",
            f"Output      : {Path(args.output).resolve()}",
            "", "SUMMARY", f"  total: {len(done) + len(dupes)}", f"  done this run: {len(done)}",
            "  already done (skipped): 0", f"  skipped on purpose: {len(dupes)}", f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", done), ("SKIPPED ON PURPOSE: repeated URL", dupes),
                         ("ERRORS", errors), ("WARNINGS", [])):
        text += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            text += [f"  {item}", f"      {detail}"]
        if not items:
            text.append("  (none)")
    log.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"{len(done)} rows -> {args.output}\nLog: {log.resolve()}")


if __name__ == "__main__":
    main()
