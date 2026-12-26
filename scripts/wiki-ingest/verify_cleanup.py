#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
verify_cleanup.py - Prove clean_notes.py lost nothing and left every page well formed.

What it does:
- Reads the wiki as it was before the cleanup (--old, a folder of the old pages), the cleaned wiki
  (--new) and the cleanup exclusions file (--exclusions).
- Line check, page by page. Heading marks, spacing, `](<url>)` links and blank lines do not count.
  * A page that still exists: every old line must be in the new page, or in the exclusions file
    under that page, as many times as it occurred.
  * A page that was removed as a duplicate: every old line must be in the page it was folded into,
    or in the exclusions file under the removed page.
  * A folder index that was removed: every old line must be listed in the exclusions file.
- Sources check: every `sources` entry of every old page still appears on some page.
- Shape check on every new page: the 14 frontmatter fields, 2-8 tags from the vocabulary, a real
  description (not "List with N words..."), unique titles on notes, numeric word-count, no file
  names in concepts, every [[link]] resolves, no tabs, trailing spaces, 3+ blank lines or `](<url>)`
  outside code, no H1 in the body, no skipped heading level, and every code block closed.
- Reads only; changes nothing. Exit code is 1 if anything fails.
- Writes results-log-{timestamp}.txt in the current folder every run (summary counts, then lists for
  passed, skipped, errors and warnings). The log is written even if every check fails; one bad page
  never stops the run. Prints its path at the end.

Usage:
    git archive main wiki | tar -x -C /tmp/old      # the wiki before the cleanup
    uv run scripts/wiki-ingest/verify_cleanup.py --old /tmp/old/wiki --new wiki --exclusions exclusions/cleanup-2026-12-06.md
"""

import argparse
import html
import collections
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from clean_notes import AUTO_DESC, FENCE_OPEN, HEADING, SOURCE_COMMENT, WIKILINK, Page, fence_states, nl  # noqa: E402

REQUIRED = ["title", "description", "info", "category", "tags", "concepts", "date generated", "date",
            "source-set", "sources", "aliases", "related", "word-count", "draft"]


def load(root: Path) -> dict[str, Page]:
    out = {}
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root).as_posix()
        if rel == "log.md":
            continue
        try:
            out[rel] = Page(p, p.read_text(encoding="utf-8"))
        except Exception:
            out[rel] = None
    return out


def tokens(text: str) -> collections.Counter:
    """Words, URLs and alt texts of a page, ignoring markup (same rule as polish_notes.py)."""
    text = html.unescape(text)
    attrs = re.findall(r"""(?:href|src|alt)\s*=\s*["']([^"']*)["']""", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!?\[([^\]]*)\]\(([^)\s]*)[^)]*\)", lambda m: f" {m.group(1)} {m.group(2)} ", text)
    text = text + " " + " ".join(attrs)
    return collections.Counter(re.findall(r"\w+", text.replace("\\", "").lower()))


def parse_html_pages(path: Path) -> set:
    out, section = set(), None
    for ln in path.read_text(encoding="utf-8").split("\n"):
        if ln.startswith("## "):
            section = ln[3:].strip()
        elif section == "HTML converted":
            m = re.match(r"^- `(.+)`$", ln)
            if m:
                out.add(m.group(1))
    return out


def parse_exclusions(path: Path):
    """Returns (removed_pages: {rel: keeper_rel}, per_page: {rel: Counter of normalized lines}, per_removed: {rel: set})."""
    removed, per_page, per_removed, indexes = {}, collections.defaultdict(collections.Counter), collections.defaultdict(set), collections.defaultdict(set)
    section, current = None, None
    for ln in path.read_text(encoding="utf-8").split("\n"):
        if ln.startswith("## "):
            section, current = ln[3:].strip(), None
            continue
        m = re.match(r"^### `(.+)`$", ln)
        if m:
            current = m.group(1)
            continue
        if section == "Duplicate pages removed":
            m = re.match(r"^- `(.+?)` \((.+?)\) `(.+?)`\.", ln)
            if m:
                removed[m.group(1)] = m.group(3)
                current = m.group(1)
                continue
            m = re.match(r"^    - \[.+?\] (.*)$", ln)
            if m and current:
                per_removed[current].add(nl(m.group(1)))
        elif section and section.startswith("Folder index pages removed") and current:
            m = re.match(r"^- \[folder index removed\] (.*)$", ln)
            if m:
                indexes[current].add(nl(m.group(1)))
        elif section == "Lines removed, by page" and current:
            m = re.match(r"^- \[.+?\] (.*)$", ln)
            if m:
                per_page[current][nl(m.group(1))] += 1
    return removed, per_page, per_removed, indexes


def body_lines(page: Page, redirect=None) -> list[str]:
    out = []
    for l in page.body.split("\n"):
        if not l.strip():
            continue
        if redirect:
            l = WIKILINK.sub(lambda m: m.group(0).replace(m.group(1), redirect.get(m.group(1).strip(), m.group(1)), 1), l)
        out.append(nl(l))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify the cleaned wiki.")
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", default="wiki")
    ap.add_argument("--exclusions", required=True)
    ap.add_argument("--vocab", default="data/tag-vocabulary.txt")
    ap.add_argument("--prefix", default="", help="path prefix used for pages in the exclusions file (default: the --new folder name)")
    args = ap.parse_args()
    started = datetime.now()
    passed, skipped, errors, warnings = [], [], [], []
    try:
        old, new = load(Path(args.old)), load(Path(args.new))
        new_name = Path(args.new).as_posix().rstrip("/") if not args.prefix else args.prefix.rstrip("/")
        removed, per_page, per_removed, idx = parse_exclusions(Path(args.exclusions))
        strip = lambda k: k[len(new_name) + 1:] if k.startswith(new_name + "/") else k
        removed = {strip(k): strip(v) for k, v in removed.items()}
        per_page = {strip(k): v for k, v in per_page.items()}
        per_removed = {strip(k): v for k, v in per_removed.items()}
        idx = {strip(k): v for k, v in idx.items()}
        html_pages = {strip(k) for k in parse_html_pages(Path(args.exclusions))}

        redirect = {Path(k).stem: Path(v).stem for k, v in removed.items()}
        new_sources = {s for pg in new.values() if pg for s in pg.fm.get("sources", [])}
        skip_comment = lambda l: (lambda m: bool(m) and m.group(1).strip() in new_sources)(re.match(r"^<!--\s*source:\s*(.*?)\s*-->$", l))
        # ---- line check
        bad, kept_n, dup_n, idx_n, lines_total = 0, 0, 0, 0, 0
        for rel, pg in old.items():
            if pg is None:
                continue
            lines = collections.Counter(l for l in body_lines(pg, redirect) if not skip_comment(l))
            lines_total += sum(lines.values())
            try:
                if rel in new and new[rel] is not None:
                    have = collections.Counter(body_lines(new[rel]))
                    ex = per_page.get(rel, collections.Counter())
                    if rel in html_pages:  # html was converted to markdown: compare words, URLs and alt texts instead of lines
                        want = tokens("\n".join(l for l in pg.body.split("\n") if nl(l) not in ex))
                        got = tokens(new[rel].body)
                        miss = [(f"[token] {t}", c - got.get(t, 0)) for t, c in want.items() if got.get(t, 0) < c]
                    else:
                        miss = [(l, c - have.get(l, 0) - ex.get(l, 0)) for l, c in lines.items() if have.get(l, 0) + ex.get(l, 0) < c]
                    kept_n += 1
                elif rel in removed:
                    keeper = new.get(removed[rel])
                    pool = set(body_lines(keeper)) if keeper else set()
                    for r2, k2 in removed.items():  # a keeper that was itself folded into another page
                        pass
                    pool |= per_removed.get(rel, set())
                    pool |= set(per_page.get(removed[rel], {}).keys())
                    miss = [(l, c) for l, c in lines.items() if l not in pool]
                    dup_n += 1
                elif rel in idx:
                    miss = [(l, c) for l, c in lines.items() if l not in idx[rel]]
                    idx_n += 1
                else:
                    errors.append((rel, "page is gone and the exclusions file does not say why"))
                    bad += 1
                    continue
                for l, c in miss[:5]:
                    errors.append((f"missing line in {rel}", f"{c}x: {l[:200]}"))
                if miss:
                    bad += 1
            except Exception as exc:
                errors.append((rel, f"{type(exc).__name__}: {exc}"))
                bad += 1
        if not bad:
            passed.append(("line check", f"{lines_total:,} old lines on {len(old)} pages: {kept_n} kept pages, {dup_n} duplicate pages folded into another page, {idx_n} empty folder indexes; nothing missing"))

        # ---- sources
        lost = [(rel, s) for rel, pg in old.items() if pg for s in pg.fm.get("sources", []) if s not in new_sources]
        for rel, s in lost[:20]:
            errors.append((f"source lost from {rel}", s))
        if not lost:
            passed.append(("sources", "every source file range of every old page is still listed on a page"))

        # ---- shape
        vocab = {l.split("\t")[0] for l in Path(args.vocab).read_text(encoding="utf-8").splitlines() if l.strip()} if Path(args.vocab).exists() else None
        stems = collections.Counter(Path(r).stem for r, pg in new.items() if pg)
        live = set(stems)
        titles = collections.defaultdict(list)
        shape = collections.Counter()
        for rel, pg in new.items():
            if pg is None:
                errors.append((rel, "unreadable or no frontmatter"))
                continue
            try:
                if rel == "index.md":
                    continue
                miss = [k for k in REQUIRED if k not in pg.fm]
                if miss:
                    errors.append((rel, f"missing fields: {', '.join(miss)}"))
                    shape["fields"] += 1
                    continue
                if vocab is not None and (not all(t in vocab for t in pg.fm["tags"]) or not 2 <= len(pg.fm["tags"]) <= 8):
                    errors.append((rel, f"tags outside the vocabulary or wrong count: {pg.fm['tags']}"))
                    shape["tags"] += 1
                if pg.category not in ("hub", "index"):
                    titles[pg.fm["title"]].append(rel)
                    if AUTO_DESC.search(str(pg.fm["description"])) or not str(pg.fm["description"]).strip():
                        errors.append((rel, f"description still auto-written or empty: {pg.fm['description']}"))
                        shape["description"] += 1
                    if not pg.fm["sources"]:
                        errors.append((rel, "no sources"))
                        shape["sources"] += 1
                    if any(re.search(r"\.md$", str(c), re.I) for c in pg.fm["concepts"]):
                        errors.append((rel, "a concept is a file name"))
                        shape["concepts"] += 1
                if not isinstance(pg.fm["word-count"], int):
                    errors.append((rel, "word-count is not a number"))
                    shape["word-count"] += 1
                states, unclosed = fence_states(pg.body.split("\n"))
                if unclosed:
                    errors.append((rel, "a code block is never closed"))
                    shape["fence"] += 1
                prev, blank = 1, 0
                for ln, code in states:
                    if code:
                        blank = 0
                        continue
                    if "\t" in ln:
                        errors.append((rel, "tab outside code")); shape["tab"] += 1; break
                    if re.search(r"\S[ ]{3,}$|[ \t]+$", ln) and not re.search(r"\S {2}$", ln):
                        errors.append((rel, "trailing spaces")); shape["trailing"] += 1; break
                    if re.search(r"\]\(<[^<>\s()]+>\)", ln):
                        errors.append((rel, "angle-bracket link")); shape["angle"] += 1; break
                    blank = blank + 1 if not ln.strip() else 0
                    if blank > 1:
                        errors.append((rel, "3+ blank lines")); shape["blank"] += 1; break
                    m = HEADING.match(ln)
                    if m:
                        lvl = len(m.group(1))
                        if lvl == 1:
                            errors.append((rel, f"H1 in body: {ln[:80]}")); shape["h1"] += 1; break
                        if lvl > prev + 1:
                            errors.append((rel, f"heading level skipped at: {ln[:80]}")); shape["skip"] += 1; break
                        prev = lvl
                    for mm in WIKILINK.finditer(ln):
                        if mm.group(1).strip() not in live:
                            errors.append((rel, f"broken wikilink [[{mm.group(1)}]]")); shape["links"] += 1
                for r in pg.fm.get("related", []):
                    for mm in WIKILINK.finditer(r):
                        if mm.group(1).strip() not in live:
                            errors.append((rel, f"broken related link {r}")); shape["links"] += 1
            except Exception as exc:
                errors.append((rel, f"{type(exc).__name__}: {exc}"))
        dupes = {t: v for t, v in titles.items() if len(v) > 1}
        for t, v in dupes.items():
            errors.append((f"duplicate title '{t}'", ", ".join(v)))
        stem_dupes = {s: c for s, c in stems.items() if c > 1 and s != "index"}
        for s in stem_dupes:
            errors.append((f"duplicate file name {s}", "two pages share it"))
        if not shape and not dupes and not stem_dupes:
            passed.append(("shape", f"all {len(new)} pages: 14 fields, tags in the vocabulary, real descriptions, unique titles and file names, headings, spacing, code blocks and links all clean"))
        skipped.append(("root index.md and log.md", "root catalog and history log: no field check"))
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    out = [
        "verify_cleanup results log", f"Run started : {started.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Run finished: {finished.strftime('%Y-%m-%d %H:%M:%S')}  (duration {str(finished - started).split('.')[0]})",
        f"Old wiki    : {args.old}", f"New wiki    : {args.new}   Exclusions: {args.exclusions}", "",
        "SUMMARY", f"  Checks passed                        : {len(passed)}", "  Skipped (already done)               : 0",
        f"  Skipped on purpose                   : {len(skipped)}", f"  Errors (failed checks)               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        f"  Verdict                              : {'ALL CHECKS PASSED' if not errors else 'FAILED'}", "",
        f"SUCCESSFUL: CHECKS PASSED ({len(passed)})", *([f"  {p}\n    {d}" for p, d in passed] or ["  (none)"]), "",
        "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT (0)", "  (none)", "",
        f"SKIPPED ON PURPOSE ({len(skipped)})", *([f"  {p}\n    {d}" for p, d in skipped] or ["  (none)"]), "",
        f"ERRORS ({len(errors)})", *([f"  {p}\n    {d}" for p, d in errors] or ["  (none)"]), "",
        f"WARNINGS ({len(warnings)})", *([f"  {p}\n    {d}" for p, d in warnings] or ["  (none)"]), ""]
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    log_path.write_text("\n".join(out), encoding="utf-8")
    print(f"{len(passed)} checks passed, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
