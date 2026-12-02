#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdownify", "beautifulsoup4", "numpy"]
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
  so any missing or changed word makes the chunk containing it fail. Text the
  conversion ADDED inside a chunk (list numbers, image alt text, link labels) is
  tolerated: a chunk also passes if it splits into two pieces that both occur
  in the notes within 80 characters of each other. A deletion cannot pass this
  way, because no split of the chunk can skip the deleted letters.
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



def urls(text: str) -> set:
    return {u.rstrip(".,;:'\"") for u in URL_RE.findall(html.unescape(text))}


MD_DEST_RE = re.compile(r"\]\((?:<[^>]*>|(?:[^()\s]|\([^()]*\))*)(?:\s+\"[^\"]*\")?\)")
ANGLE_URL_RE = re.compile(r"<https?://[^>]*>")
BARE_URL_RE = re.compile(r"https?://[^\s<>\"'\[\]]+")


def chars(text: str) -> str:
    """Letters and digits only, lowercase. Spacing, punctuation and markup differences vanish."""
    text = html.unescape(text).lower()
    # URLs are compared separately, as whole strings. Remove Markdown link targets (which may
    # contain parentheses), <autolinks> and bare URLs so conversion differences do not matter.
    text = MD_DEST_RE.sub("]", text)
    text = ANGLE_URL_RE.sub(" ", text)
    text = BARE_URL_RE.sub(" ", text)
    # List markers and heading numbers are added or renumbered by conversion ("1. x", "## 1. x").
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+)?(?:\d+[.)]|[-*+•])\s+", " ", text)
    return re.sub(r"[\W_]+", "", text)


class Corpus:
    """The notes' reduced text plus a sorted array of hashes of every n-character window,
    so a chunk can be looked up in one step instead of scanning megabytes of text."""

    def __init__(self, text: str, n: int):
        import numpy as np
        self.np, self.n, self.text = np, n, text
        self.weights = np.random.default_rng(12345).integers(1, 2**63, n, dtype=np.uint64)
        arr = self._codes(text)
        total = len(arr) - n + 1
        hashed = np.zeros(max(total, 0), dtype=np.uint64)
        for k in range(n):
            if total > 0:
                hashed += arr[k:k + total] * self.weights[k]
        self.hashes = np.unique(hashed)

    def _codes(self, s: str):
        return self.np.frombuffer(s.encode("utf-32-le"), dtype=self.np.uint32).astype(self.np.uint64)

    def missing(self, src: str):
        """Cut src into n-character chunks; return the chunks absent from the corpus.
        Any deleted or changed text inside a chunk makes that chunk fail to match."""
        np, n = self.np, self.n
        out = []
        full = len(src) // n
        if full:
            codes = self._codes(src[:full * n]).reshape(full, n)
            h = (codes * self.weights).sum(axis=1, dtype=np.uint64)
            pos = np.searchsorted(self.hashes, h)
            pos[pos >= len(self.hashes)] = 0
            absent = (self.hashes[pos] != h) if len(self.hashes) else np.ones(full, dtype=bool)
            out += [c for c in (src[i * n:(i + 1) * n] for i in np.nonzero(absent)[0])
                    if not self._split_match(c)]
        tail = src[full * n:]
        if tail and tail not in self.text and not self._split_match(tail):
            out.append(tail)
        return out

    def _split_match(self, chunk: str, gap: int = 80, min_piece: int = 3) -> bool:
        """True when the chunk is the notes' text with something inserted: the chunk splits into
        a left and a right piece that both occur in the notes, the right one starting at most
        `gap` characters after the left one ends. Typical inserts are list numbers, image alt
        text and link labels added by the Markdown conversion. A deletion cannot match this way,
        because no split of the chunk can skip the deleted letters."""
        text = self.text
        for k in range(min_piece, len(chunk) - min_piece + 1):
            left, right = chunk[:k], chunk[k:]
            i, tries = text.find(left), 0
            while i != -1 and tries < 400:
                if text.find(right, i + len(left), i + len(left) + gap + len(right)) != -1:
                    return True
                i, tries = text.find(left, i + 1), tries + 1
        return False


def spans(src_chars: str, corpus: "Corpus", n: int):
    return corpus.missing(src_chars)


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
        corpus_chars = Corpus(chars(corpus), args.window)
        corpus_urls = urls(corpus)
        corpus_text = html.unescape(corpus)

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
                # A URL counts as present when it appears literally in the notes' or exclusions' text.
                miss_urls = sorted(u for u in urls(raw_text) if u not in corpus_urls and u not in corpus_text
                                   and u.rstrip("/") not in corpus_text)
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
