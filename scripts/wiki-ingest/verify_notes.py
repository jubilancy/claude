#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdownify", "beautifulsoup4"]
# ///
"""
verify_notes.py - Check that every word and URL in the source files reached a note or an exclusions file.

What it does:
- Reads the same topic specs as compile_notes.py and collects every raw file
  they mention (included or excluded).
- Turns each source file into plain text (HTML is parsed), keeps only letters
  and digits, and cuts the result into 32-character chunks. Every chunk must
  occur somewhere in the same reduced text of the notes (wiki/*.md) or the
  exclusions files (exclusions/*.md). Chunks that do not are reported as
  uncovered. Spacing, punctuation and Markdown markup differences are ignored,
  so any missing or changed word makes the chunk containing it fail.
- Checks that every URL in each source file also occurs in the notes or
  exclusions text.
- A file counts as covered only when it has no uncovered spans and no missing
  URLs. A file excluded because it duplicates another passes only if its text
  really is in the kept file; any unique lines it had are reported as gaps.
- Reads only; changes nothing. Exit code is 1 if any gap is found.
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for covered, skipped and errors, plus warnings (gaps). The log
  is written even if every file fails; one bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/verify_notes.py topics/*.toml
    uv run scripts/wiki-ingest/verify_notes.py topics/music-and-listening.toml --raw raw --wiki wiki --exclusions exclusions
    uv run scripts/wiki-ingest/verify_notes.py topics/*.toml --window 16   # stricter
"""

import argparse
import html
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path

URL_RE = re.compile(r"https?://[^\s)>\]\"'<]+")
HTML_TAG_RE = re.compile(r"<(p|ul|ol|li|h[1-6]|div|a|br|pre|table|span)\b", re.I)


def source_text(path: Path):
    """Return (visible text, raw text without frontmatter). URLs are taken from the raw text."""
    raw = path.read_text(encoding="utf-8")
    raw = re.sub(r"\A---\n.*?\n---\n?", "", raw, flags=re.S)  # frontmatter is logged in exclusions
    if raw.lstrip().startswith("<") and len(HTML_TAG_RE.findall(raw)) >= 3:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(raw, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for block in soup.find_all(["li", "p", "div", "tr", "pre", "h1", "h2", "h3", "h4", "h5", "h6"]):
            block.append("\n")  # block ends are word breaks; inline tags (span, a, b) are not
        return soup.get_text(""), raw
    return raw, raw


def words(text: str) -> list:
    text = html.unescape(text).lower()
    text = URL_RE.sub(" ", text)  # URLs are compared separately, as whole strings
    text = re.sub(r"(?m)^\s*(?:\d+[.)]|[-*+•])\s+", " ", text)  # list markers are added or renumbered by conversion
    text = re.sub(r"[\\`*_#>\[\]()<>|~{}\"“”‘’'!?,;:]", " ", text)
    return re.sub(r"[\s/.=&?-]+", " ", text).split()


def urls(text: str) -> set:
    return {u.rstrip(".,;:'\"") for u in URL_RE.findall(html.unescape(text))}


def chars(text: str) -> str:
    """Letters and digits only, lowercase. Spacing, punctuation and markup differences vanish."""
    text = html.unescape(text).lower()
    text = URL_RE.sub(" ", text)  # URLs are compared separately, as whole strings
    text = re.sub(r"(?m)^\s*(?:\d+[.)]|[-*+•])\s+", " ", text)  # list markers are added or renumbered by conversion
    return re.sub(r"[\W_]+", "", text)


def spans(src_chars: str, corpus_chars: str, n: int):
    """Cut the source into n-character chunks; return the chunks missing from the corpus.
    Any deleted or changed text inside a chunk makes that chunk fail to match."""
    out = []
    for i in range(0, len(src_chars), n):
        chunk = src_chars[i:i + n]
        if chunk not in corpus_chars:
            out.append(chunk)
    return out


def write_results_log(log_path, meta, covered, skipped, errors, warnings):
    lines = [
        "verify_notes results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Specs       : {', '.join(meta['specs'])}",
        f"Raw folder  : {meta['raw']}",
        f"Checked in  : {meta['wiki']} and {meta['exclusions']}",
        f"Chunk size  : {meta['window']} characters (letters and digits only)",
        "",
        "SUMMARY",
        f"  Source files checked                 : {meta['total']}",
        f"  Fully covered                        : {len(covered)}",
        f"  Skipped (already done)               : 0",
        f"  Skipped on purpose (not text)        : {len(skipped)}",
        f"  Errors                               : {len(errors)}",
        f"  Files with gaps (see WARNINGS)       : {len(warnings)}",
        f"  Verdict                              : {'ALL COVERED' if not warnings and not errors else 'GAPS FOUND, NOT SAFE TO DELETE'}",
        "",
        f"SUCCESSFUL: FULLY COVERED ({len(covered)})",
    ]
    lines += [f"  {p}\n    {d}" for p, d in covered] or ["  (none)"]
    lines += ["", "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT (0)", "  (none)"]
    lines += ["", f"SKIPPED ON PURPOSE ({len(skipped)})"]
    lines += [f"  {p}\n    {w}" for p, w in skipped] or ["  (none)"]
    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {p}\n    {e}" for p, e in errors] or ["  (none)"]
    lines += ["", f"WARNINGS: GAPS ({len(warnings)})"]
    lines += [f"  {p}\n    {w}" for p, w in warnings] or ["  (none)"]
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify source coverage in compiled notes.")
    ap.add_argument("specs", nargs="+")
    ap.add_argument("--raw", default="raw")
    ap.add_argument("--wiki", default="wiki")
    ap.add_argument("--exclusions", default="exclusions")
    ap.add_argument("--window", type=int, default=32, help="chunk size in characters (default 32)")
    args = ap.parse_args()

    started = datetime.now()
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    raw = Path(args.raw)
    covered, skipped, errors, warnings, files = [], [], [], [], {}

    try:
        corpus = ""
        for folder in (Path(args.wiki), Path(args.exclusions)):
            for p in sorted(folder.glob("*.md")):
                corpus += "\n" + p.read_text(encoding="utf-8")
        corpus_chars = chars(corpus)
        corpus_urls = urls(corpus)

        for sp in args.specs:
            try:
                spec = tomllib.loads(Path(sp).read_text(encoding="utf-8"))
                for sec in spec.get("section", []):
                    for e in sec.get("files", []):
                        files.setdefault(e if isinstance(e, str) else e["path"], sp)
                for ex in spec.get("exclude", []):
                    files.setdefault(ex["path"], sp)
            except Exception as exc:
                errors.append((sp, f"{type(exc).__name__}: {exc}"))

        for rel, sp in sorted(files.items()):
            try:
                path = raw / rel
                if path.suffix.lower() not in {".md", ".txt", ".html", ".csv", ".mdx", ".astro", ".yaml", ".yml"}:
                    skipped.append((rel, "not a text file; copied as-is, nothing to compare"))
                    continue
                text, raw_text = source_text(path)
                miss_spans = spans(chars(text), corpus_chars, args.window)
                trimmed = {c.rstrip("/") for c in corpus_urls}
                miss_urls = sorted(u for u in urls(raw_text) if u not in corpus_urls and u.rstrip("/") not in trimmed)
                if miss_spans or miss_urls:
                    msg = []
                    if miss_spans:
                        msg.append(f"{len(miss_spans)} uncovered {args.window}-character chunks, first (letters and digits only): \"{miss_spans[0]}\"")
                    if miss_urls:
                        msg.append(f"{len(miss_urls)} URLs missing, first: {miss_urls[0]}")
                    warnings.append((rel, "; ".join(msg)))
                else:
                    covered.append((rel, f"{len(chars(text))} letters and digits, {len(urls(raw_text))} URLs, all present"))
            except Exception as exc:  # one bad file never stops the run
                errors.append((rel, f"{type(exc).__name__}: {exc}"))
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))

    finished = datetime.now()
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
            "duration": str(finished - started).split(".")[0], "specs": args.specs, "raw": str(raw),
            "wiki": args.wiki, "exclusions": args.exclusions, "window": args.window, "total": len(files)}
    write_results_log(log_path, meta, covered, skipped, errors, warnings)
    print(f"{len(covered)} covered, {len(warnings)} with gaps, {len(skipped)} skipped, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if (warnings or errors) else 0


if __name__ == "__main__":
    sys.exit(main())
