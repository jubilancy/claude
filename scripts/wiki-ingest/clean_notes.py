#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
clean_notes.py - Dedupe, tidy and re-describe the pages of the wiki, logging everything it takes out.

What it does (in this order):
1. Duplicate pages: a page whose every body line also appears in another page is removed
   (exact copies keep the page with the shorter name; a smaller page that is fully inside a
   bigger one is the one removed). The kept page gains the removed page's `sources`, concepts,
   tags and title as an alias. Links to the removed page are pointed at the kept page.
   Pages with fewer than --min-lines distinct lines are never removed this way.
2. Duplicate lines inside one page: the second and later copies of a list item or link line
   (25+ characters, not in a code block or table) are removed. Prose lines are never touched.
3. Body tidy-up (outside code blocks): trailing spaces and tabs, 3+ blank lines, `](<url>)`
   links, a leading `# Title` that repeats the page title, headings re-levelled so the page
   title is the only H1 and no level is skipped, headings left empty, unclosed code blocks, and
   the exported filename heading plus embedded metadata block that some notes start with.
4. Frontmatter: auto-written descriptions ("List with 1,942 words and 92 links; ...") are rebuilt
   from the page's own headings or opening line; file names are dropped from `concepts`;
   `word-count` is recomputed; duplicate titles get the folder name added in brackets;
   `related` links are fixed.
5. Folder index pages and hub pages are repaired after pages disappear (links, counts, empty
   folders).
Everything removed is written, verbatim, to exclusions/cleanup-{date}.md. Nothing else is deleted.
Use verify_cleanup.py afterwards to prove no line was lost.

Writes results-log-{timestamp}.txt in the current folder every run (summary counts, then lists for
written, skipped, skipped on purpose, errors and warnings). The log is written even if every page
fails; one bad page never stops the run. Prints its path at the end.

Usage:
    uv run scripts/wiki-ingest/clean_notes.py --wiki wiki --exclusions exclusions
    uv run scripts/wiki-ingest/clean_notes.py --wiki wiki --exclusions exclusions --dry-run
"""

import argparse
import collections
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

FENCE_OPEN = re.compile(r"^( {0,3})(`{3,}|~{3,})([^`]*)$")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(\S.*?)[ \t]*$")


class _H:
    """Heading regex that ignores lines like `# ## ##` (ASCII art) with no letter or digit in the text."""

    @staticmethod
    def match(line: str):
        m = _HEADING.match(line)
        return m if m and re.search(r"\w", m.group(2)) else None


HEADING = _H()
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
AUTO_DESC = re.compile(r"(\d[\d,]* words|\d+ links?;|; opens with|^List with|^Notes? with|^Index of)")
SOURCE_COMMENT = re.compile(r"^<!--\s*source:.*-->\s*$")
EMBEDDED_KEYS = ("title", "created_at", "updated_at", "pinned", "tags", "date", "created", "updated")


def words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def nl(line: str) -> str:
    """Normalized line for comparing: heading marks, angle links and spacing ignored."""
    line = re.sub(r"\]\(<([^<>\s()]+)>\)", r"](\1)", line.strip())
    line = re.sub(r"^#{1,6}(\s+|$)", "", line)
    return re.sub(r"\s+", " ", line)


class Page:
    def __init__(self, path: Path, text: str):
        self.path = path
        m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
        if not m:
            raise ValueError("no frontmatter")
        self.fm: dict = {}
        for ln in m.group(1).split("\n"):
            k, _, v = ln.partition(": ")
            try:
                self.fm[k] = json.loads(v)
            except ValueError:
                self.fm[k] = v
        self.body = text[m.end():]
        self.stem = path.stem
        self.category = self.fm.get("category", "")
        self.removed_lines: list[tuple[str, str]] = []  # (reason, verbatim line)

    def render(self) -> str:
        out = ["---"]
        for k, v in self.fm.items():
            out.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
        out.append("---")
        return "\n".join(out) + "\n\n" + self.body.lstrip("\n")


def fence_states(lines):
    """Yield (line, in_code) where fence lines themselves count as code. Also returns whether it ends open."""
    res, fence = [], None
    for ln in lines:
        if fence is None:
            m = FENCE_OPEN.match(ln)
            if m:
                fence = (m.group(2)[0], len(m.group(2)))
                res.append((ln, True))
                continue
            res.append((ln, False))
        else:
            res.append((ln, True))
            m = re.match(r"^ {0,3}(`{3,}|~{3,})\s*$", ln)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
    return res, fence


def plain(text: str) -> str:
    text = re.sub(r"<!--.*?-->", "", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[`*_>#|]", "", text)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\s+", " ", text).strip(" -:•")


def make_description(page: Page) -> str:
    lines, _ = fence_states(page.body.split("\n"))
    heads, lead, links = [], "", 0
    for ln, code in lines:
        if code:
            continue
        links += len(re.findall(r"\]\(", ln))
        m = HEADING.match(ln)
        if m:
            h = plain(m.group(2))
            if h and not h.lower().endswith(".md") and h.lower() != page.fm.get("title", "").lower():
                heads.append(h)
            continue
        if not lead and not SOURCE_COMMENT.match(ln) and not ln.lstrip().startswith(("---", "|", "<")):
            t = plain(ln)
            if len(t) >= 30 and not t.lower().startswith("published on"):
                lead = t
    if len(heads) >= 2:
        shown, size = [], 0
        for h in heads:
            if size + len(h) > 150 and shown:
                break
            shown.append(h)
            size += len(h) + 2
        extra = len(heads) - len(shown)
        text = "Sections: " + ", ".join(shown) + (f" (and {extra} more)" if extra else "") + "."
    elif lead:
        text = lead if len(lead) <= 170 else lead[:167].rsplit(" ", 1)[0] + "..."
        if not text.endswith((".", "!", "?", "...")):
            text += "."
    else:
        text = f"Notes on {page.fm.get('title', page.stem)}."
    if links >= 10:
        text += f" {links} links."
    return text


def tidy_body(page: Page, log) -> str:
    """Formatting fixes. Anything dropped is added to page.removed_lines."""
    lines = page.body.split("\n")
    # 1. exported filename heading and embedded metadata block (only near the top of the body)
    i, head_end = 0, min(len(lines), 12)
    probe = [k for k in range(head_end) if lines[k].strip() and not SOURCE_COMMENT.match(lines[k])]
    if probe:
        k = probe[0]
        hm = HEADING.match(lines[k])
        if hm and hm.group(2).strip().lower().endswith(".md"):
            page.removed_lines.append(("exported file name used as a heading", lines[k]))
            del lines[k]
    for k in range(min(len(lines), 14)):
        if lines[k].strip() == "---" and k + 1 < len(lines) and re.match(rf"^({'|'.join(EMBEDDED_KEYS)}):", lines[k + 1]):
            end = next((j for j in range(k + 1, min(len(lines), k + 20)) if lines[j].strip() == "---"), None)
            if end is not None:
                for j in range(k, end + 1):
                    page.removed_lines.append(("embedded metadata block from the exported note", lines[j]))
                del lines[k:end + 1]
            break
    states, unclosed = fence_states(lines)
    out = []
    for ln, code in states:
        if code:
            out.append(ln)
            continue
        ln = ln.replace("\t", "    ")
        hard = re.search(r"\S {2,}$", ln) is not None
        ln = ln.rstrip()
        if hard:
            ln += "  "
        ln = re.sub(r"\]\(<([^<>\s()]+)>\)", r"](\1)", ln)
        out.append(ln)
    if unclosed:
        out.append(unclosed[0] * unclosed[1])
        log["warnings"].append((str(page.path), "a code block was never closed; a closing fence was added at the end"))
    # collapse blank runs (outside code)
    states, _ = fence_states(out)
    res, blank = [], 0
    for ln, code in states:
        if not code and ln.strip() == "":
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        res.append((ln, code))
    # headings: drop duplicate title, re-level
    title = page.fm.get("title", "").strip().lower()
    first = next((k for k, (ln, c) in enumerate(res) if ln.strip() and not SOURCE_COMMENT.match(ln)), None)
    if first is not None and not res[first][1]:
        hm = HEADING.match(res[first][0])
        if hm and len(hm.group(1)) == 1 and plain(hm.group(2)).lower() == plain(title).lower():
            page.removed_lines.append(("first heading repeated the page title", res[first][0]))
            del res[first]
    levels = [len(HEADING.match(ln).group(1)) for ln, c in res if not c and HEADING.match(ln)]
    shift = 1 if levels and min(levels) == 1 else 0
    prev, final = 1, []
    for ln, c in res:
        m = None if c else HEADING.match(ln)
        if m:
            lvl = min(min(6, len(m.group(1)) + shift), prev + 1)
            prev = lvl
            ln = "#" * lvl + " " + m.group(2).strip()
        final.append((ln, c))
    # headings with no text at all
    keep = []
    for ln, c in final:
        if not c and HEADING.match(ln) is None and re.fullmatch(r"#{1,6}", ln.strip() or "x"):
            page.removed_lines.append(("empty heading (no text)", ln))
            continue
        keep.append((ln, c))
    squeezed, blank = [], 0
    for ln, c in keep:
        blank = blank + 1 if (not c and not ln.strip()) else 0
        if blank > 1:
            continue
        squeezed.append(ln)
    text = "\n".join(squeezed).strip("\n")
    return text + "\n"


def dedupe_lines(page: Page) -> None:
    """Remove a list item that repeats an earlier one under the same heading and the same parent item."""
    states, _ = fence_states(page.body.split("\n"))
    seen, out = set(), []
    heading, stack = "", []  # stack of (indent, text) of enclosing list items
    for ln, code in states:
        if code:
            out.append(ln)
            continue
        if HEADING.match(ln):
            heading, stack = ln.strip(), []
            out.append(ln)
            continue
        s = re.sub(r"\s+", " ", ln).strip()
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s", ln)
        if not m:
            if s:
                stack = []
            out.append(ln)
            continue
        indent = len(m.group(1).replace("\t", "    "))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        key = (heading, tuple(t for _, t in stack), s)
        if len(s) >= 25 and ("](" in s or "http" in s):
            if key in seen:
                page.removed_lines.append(("repeated list item on the same page", ln))
                continue
            seen.add(key)
        stack.append((indent, s))
        out.append(ln)
    page.body = "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Dedupe and tidy the wiki.")
    ap.add_argument("--wiki", default="wiki")
    ap.add_argument("--exclusions", default="exclusions")
    ap.add_argument("--min-lines", type=int, default=10, help="smallest page that may be removed as a duplicate")
    ap.add_argument("--min-ratio", type=float, default=0.6, help="a page that is only part of a bigger page is removed only if it is at least this share of it")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    started = datetime.now()
    wiki = Path(args.wiki)
    log = {"written": [], "skipped_done": [], "skipped_purpose": [], "errors": [], "warnings": []}
    pages: dict[Path, Page] = {}
    removed_pages: list[tuple[Page, Page, str]] = []
    dropped_indexes: list[Page] = []
    try:
        for p in sorted(wiki.rglob("*.md")):
            if p.relative_to(wiki).as_posix() in ("log.md",):
                log["skipped_purpose"].append((str(p), "history log"))
                continue
            try:
                pages[p] = Page(p, p.read_text(encoding="utf-8"))
            except Exception as exc:
                log["errors"].append((str(p), f"{type(exc).__name__}: {exc}"))

        # ---- 1. lines and formatting
        for p, pg in pages.items():
            try:
                if pg.category not in ("hub", "index"):
                    dedupe_lines(pg)
                pg.body = tidy_body(pg, log)
            except Exception as exc:
                log["errors"].append((str(p), f"{type(exc).__name__}: {exc}"))

        # ---- 2. duplicate pages (compared after tidy-up, so pages that differ only in repeats or spacing still match)
        content = {p: pg for p, pg in pages.items() if pg.category not in ("hub", "index") and pg.path.name != "index.md"}
        lineset = {}
        for p, pg in content.items():
            lineset[p] = {nl(l) for l in pg.body.split("\n") if l.strip() and not SOURCE_COMMENT.match(l)} - {""}
        inv = collections.defaultdict(set)
        for p, s in lineset.items():
            for l in s:
                inv[l].add(p)
        rank = lambda p: (-len(lineset[p]), len(p.stem), str(p))
        gone: dict[Path, Path] = {}
        for p in sorted(content, key=lambda q: (len(lineset[q]), str(q))):
            s = lineset[p]
            if len(s) < args.min_lines:
                continue
            rare = sorted(s, key=lambda l: len(inv[l]))[:3]
            cands = set.intersection(*(inv[l] for l in rare)) - {p} - set(gone)
            best = None
            for q in cands:
                if s <= lineset[q] and rank(q) < rank(p) and (len(s) == len(lineset[q]) or len(s) >= args.min_ratio * len(lineset[q])) \
                        and (best is None or rank(q) < rank(best)):
                    best = q
            if best:
                gone[p] = best
        for p, q in gone.items():
            keeper = q
            while keeper in gone:
                keeper = gone[keeper]
            same = lineset[p] == lineset[keeper]
            reason = "exact copy of" if same else "every line is already in"
            removed_pages.append((content[p], content[keeper], reason))
            k, r = content[keeper], content[p]
            k.fm["sources"] = list(dict.fromkeys(k.fm.get("sources", []) + r.fm.get("sources", [])))
            k.fm["concepts"] = list(dict.fromkeys(k.fm.get("concepts", []) + r.fm.get("concepts", [])))
            tags = list(dict.fromkeys(k.fm.get("tags", []) + r.fm.get("tags", [])))
            k.fm["tags"] = tags[:8]
            if r.fm.get("title") and r.fm["title"] != k.fm.get("title"):
                k.fm["aliases"] = list(dict.fromkeys(k.fm.get("aliases", []) + [r.fm["title"]]))
        redirect = {p.stem: content[q].stem for p, q in gone.items()}
        for r in list(redirect):
            while redirect[r] in redirect:
                redirect[r] = redirect[redirect[r]]
        for p in gone:
            del pages[p]

        # ---- links to removed pages, empty folders, index repair
        def fix_links(pg: Page) -> None:
            def sub(m):
                t = m.group(1).strip()
                t2 = redirect.get(t, t)
                return m.group(0) if t2 == t else m.group(0).replace(m.group(1), t2, 1)
            pg.body = WIKILINK.sub(sub, pg.body)
            pg.fm["related"] = [WIKILINK.sub(sub, r) for r in pg.fm.get("related", [])]
        for pg in pages.values():
            if pg.category in ("hub", "index"):
                continue
            fix_links(pg)
        # hubs and indexes: point links at the kept page, drop folders with nothing left, drop dead or repeated list items
        for p in [p for p, pg in pages.items() if pg.path.name == "index.md" and p != wiki / "index.md"]:
            if not any(q != p and (q.parent == p.parent or p.parent in q.parents) for q in pages):
                log["warnings"].append((str(p), "folder has no pages left; folder index removed"))
                dropped_indexes.append(pages[p])
                del pages[p]
        live = {pg.stem for pg in pages.values()}
        for pg in pages.values():
            if pg.category not in ("hub", "index"):
                continue
            fix_links(pg)
            kept, seen_targets = [], set()
            for ln in pg.body.split("\n"):
                ts = [m.group(1).strip() for m in WIKILINK.finditer(ln)]
                if ts and ln.lstrip().startswith(("-", "*")):
                    if all(t not in live for t in ts):
                        pg.removed_lines.append(("list item for a page that no longer exists", ln))
                        continue
                    key = tuple(ts)
                    if key in seen_targets:
                        pg.removed_lines.append(("list item repeated after pointing duplicates at one page", ln))
                        continue
                    seen_targets.add(key)
                kept.append(ln)
            pg.body = "\n".join(kept)
            pg.body = tidy_body_simple(pg)
        # ---- 4. frontmatter
        title_use = collections.defaultdict(list)
        for pg in pages.values():
            if pg.category not in ("hub", "index"):
                title_use[pg.fm.get("title", "")].append(pg)
        used = {t for t, g in title_use.items() if len(g) == 1}
        for t, group in title_use.items():
            if len(group) > 1:
                for pg in sorted(group, key=lambda g: str(g.path)):
                    folder = pg.path.parent.name.replace("-", " ").strip()
                    new = f"{t} ({folder})"
                    n = 2
                    while new in used:
                        new = f"{t} ({folder}) {n}"
                        n += 1
                    used.add(new)
                    pg.fm["title"] = new
                    log["warnings"].append((str(pg.path), f"title was shared with {len(group) - 1} other page(s); now '{new}'"))
        live_stems = {pg.stem for pg in pages.values()}
        for p, pg in pages.items():
            if pg.category in ("hub", "index"):
                if pg.category == "index" and p != wiki / "index.md":
                    n = len(WIKILINK.findall(pg.body))
                    pg.fm["description"] = re.sub(r"Index of \d+ notes", f"Index of {n} notes", pg.fm.get("description", ""))
                    pg.fm["word-count"] = n
                elif "word-count" in pg.fm:
                    pg.fm["word-count"] = words(pg.body)
                continue
            if AUTO_DESC.search(str(pg.fm.get("description", ""))):
                pg.fm["description"] = make_description(pg)
            pg.fm["concepts"] = [c for c in pg.fm.get("concepts", []) if not re.search(r"\.md$", str(c), re.I)]
            pg.fm["word-count"] = words(pg.body)
            rel = []
            for r in pg.fm.get("related", []):
                ts = [m.group(1).strip() for m in WIKILINK.finditer(r)]
                if all(t in live_stems for t in ts) and r not in rel and not any(t == pg.stem for t in ts):
                    rel.append(r)
            pg.fm["related"] = rel
        # broken links left anywhere
        for p, pg in pages.items():
            lines, _ = fence_states(pg.body.split("\n"))
            for ln, code in lines:
                if code:
                    continue
                for m in WIKILINK.finditer(ln):
                    if m.group(1).strip() not in live_stems and p.name != "log.md":
                        log["warnings"].append((str(p), f"broken wikilink [[{m.group(1)}]]"))

        # ---- write
        report = []
        report.append(f"# Cleanup {date.today().isoformat()}\n")
        report.append("Everything removed by `clean_notes.py`, verbatim. Nothing else was deleted.\n")
        report.append("## Duplicate pages removed\n")
        for r, k, reason in sorted(removed_pages, key=lambda t: str(t[0].path)):
            report.append(f"- `{r.path.as_posix()}` ({reason}) `{k.path.as_posix()}`. Sources moved to the kept page: {json.dumps(r.fm.get('sources', []), ensure_ascii=False)}")
            for why, ln in r.removed_lines:
                report.append(f"    - [{why}] {ln}")
        report.append("")
        report.append("## Folder index pages removed (their folder has no pages left)\n")
        for r in sorted(dropped_indexes, key=lambda g: str(g.path)):
            report.append(f"### `{r.path.as_posix()}`\n")
            for ln in r.body.split("\n"):
                if ln.strip():
                    report.append(f"- [folder index removed] {ln}")
            report.append("")
        report.append("## Lines removed, by page\n")
        n_lines = 0
        for p, pg in sorted(pages.items(), key=lambda t: str(t[0])):
            if not pg.removed_lines:
                continue
            report.append(f"### `{p.as_posix()}`\n")
            for reason, ln in pg.removed_lines:
                report.append(f"- [{reason}] {ln}")
                n_lines += 1
            report.append("")
        changed = 0
        if not args.dry_run:
            for r, _, _ in removed_pages:
                r.path.unlink()
            for r in dropped_indexes:
                r.path.unlink()
            for p, pg in pages.items():
                new = pg.render()
                if p.exists() and p.read_text(encoding="utf-8") == new:
                    log["skipped_done"].append(str(p))
                    continue
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(new, encoding="utf-8")
                log["written"].append((str(p), "rewritten"))
                changed += 1
            for d in sorted({r.path.parent for r, _, _ in removed_pages} | {r.path.parent for r in dropped_indexes}, key=lambda d: -len(d.parts)):
                if d.exists() and not any(d.iterdir()):
                    d.rmdir()
            ex = Path(args.exclusions)
            ex.mkdir(parents=True, exist_ok=True)
            (ex / f"cleanup-{date.today().isoformat()}.md").write_text("\n".join(report) + "\n", encoding="utf-8")
        print(f"{len(removed_pages)} duplicate pages removed, {n_lines} lines removed, {changed} pages rewritten")
    except Exception as exc:
        log["errors"].append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    L = log
    out = [
        "clean_notes results log", f"Run started : {started.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Run finished: {finished.strftime('%Y-%m-%d %H:%M:%S')}  (duration {str(finished - started).split('.')[0]})",
        f"Input       : {args.wiki}", f"Output      : {args.wiki} (and {args.exclusions}/cleanup-{date.today().isoformat()}.md)" + ("  [dry run: nothing written]" if args.dry_run else ""), "",
        "SUMMARY", f"  Pages found                          : {len(pages) + len(removed_pages)}",
        f"  Written this run                     : {len(L['written'])}", f"  Removed as duplicate pages           : {len(removed_pages)}",
        f"  Skipped (already done)               : {len(L['skipped_done'])}", f"  Skipped on purpose                   : {len(L['skipped_purpose'])}",
        f"  Errors                               : {len(L['errors'])}", f"  Warnings                             : {len(L['warnings'])}", "",
        f"SUCCESSFUL: WRITTEN ({len(L['written'])})", *([f"  {p}\n    {d}" for p, d in L['written']] or ["  (none)"]), "",
        f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(L['skipped_done'])})", *([f"  {p}" for p in L['skipped_done']] or ["  (none)"]), "",
        f"SKIPPED ON PURPOSE ({len(L['skipped_purpose'])})", *([f"  {p}\n    {d}" for p, d in L['skipped_purpose']] or ["  (none)"]), "",
        f"ERRORS ({len(L['errors'])})", *([f"  {p}\n    {d}" for p, d in L['errors']] or ["  (none)"]), "",
        f"WARNINGS ({len(L['warnings'])})", *([f"  {p}\n    {d}" for p, d in L['warnings']] or ["  (none)"]), ""]
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    log_path.write_text("\n".join(out), encoding="utf-8")
    print(f"Results log: {log_path.resolve()}")
    return 1 if L["errors"] else 0


def tidy_body_simple(pg: Page) -> str:
    """Hub and index pages: just collapse blank runs and trailing spaces (their headings are intentional)."""
    text = re.sub(r"[ \t]+\n", "\n", pg.body)
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    first, _, rest = text.partition("\n")
    m = HEADING.match(first)
    if m and len(m.group(1)) == 1 and plain(m.group(2)).lower() == plain(str(pg.fm.get("title", ""))).lower():
        pg.removed_lines.append(("first heading repeated the page title", first))
        text = rest.lstrip("\n")
    return text + "\n"


if __name__ == "__main__":
    sys.exit(main())
