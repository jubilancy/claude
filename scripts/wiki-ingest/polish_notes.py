#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdownify"]
# ///
"""
polish_notes.py - Second tidy-up of the wiki pages: leftover HTML, ASCII art, thin descriptions, private strings.

What it does, page by page (code blocks are never touched, except ```yaml metadata blocks):
1. Metadata blocks from exported notes (`---` blocks with created_at, or ```yaml blocks of the note's own frontmatter) left in the middle of a
   page are removed; a heading that is only a file name ("### brain-dump.md") on a "short notes" page loses
   the ".md".
2. Private strings: email addresses given with --redact-email and URL access tokens (`?token=...`,
   `&access_token=...`) are replaced with "(removed)". Escaped Obsidian links (`\[\[Note|label\]\]`) become plain text (`label`).
3. HTML written as plain markdown: `<table>` blocks become GFM tables, `<a href>` becomes `[text](url)`,
   `<img>` becomes `![alt](src)`, `<b>`/`<strong>`/`<i>`/`<em>` become `**`/`*`, `<li>` lines become `- ` items,
   `<br>` outside a table becomes a markdown line break. Lines that look like code, svg, iframes, script
   and style are left alone. Each converted page is checked: every word, link address and image address of the
   old text must still be on the page, or the page is left as it was.
4. ASCII art that is not in a code block is put in a ```text block (3+ symbol-heavy lines in a row).
5. Descriptions that were only "Notes on X." are rewritten from the page's first links or lines.
Everything removed or changed is written, verbatim, to exclusions/polish-{date}.md. Run verify_cleanup.py afterwards.

Writes results-log-{timestamp}.txt in the current folder every run (summary counts, then lists for written,
skipped, skipped on purpose, errors and warnings). The log is written even if every page fails; one bad page
never stops the run. Prints its path at the end.

Usage:
    uv run scripts/wiki-ingest/polish_notes.py --wiki wiki --exclusions exclusions --redact-email a@example.com --redact-email b@example.com
    uv run scripts/wiki-ingest/polish_notes.py --wiki wiki --exclusions exclusions --dry-run
"""

import argparse
import collections
import html
import re
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from clean_notes import HEADING, SOURCE_COMMENT, Page, fence_states, plain, words  # noqa: E402

TOKEN_RE = re.compile(r"(?i)([?&](?:access_token|token|api_key|apikey|auth|sig|signature|key)=)[A-Za-z0-9_\-%.]{20,}")
CODE_LIKE = re.compile(r"(\$\{|innerHTML|=>|\bfunction\b|;\s*$|\bvar\b|\bconst\b|\blet\b|document\.|<svg|<iframe|<script|<style|</script|</style)")
ESCAPED_WIKILINK = re.compile(r"\\\[\\\[(.+?)\\\]\\\](?!\()")
INLINE_CODE = re.compile(r"(`+)(.+?)\1")


# ---------------------------------------------------------------- tokens for the html check
def tokens(text: str) -> collections.Counter:
    text = html.unescape(text)
    attrs = re.findall(r"""(?:href|src|alt)\s*=\s*["']([^"']*)["']""", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!?\[([^\]]*)\]\(([^)\s]*)[^)]*\)", lambda m: f" {m.group(1)} {m.group(2)} ", text)
    text = text + " " + " ".join(attrs)
    text = text.replace("\\", "")
    return collections.Counter(re.findall(r"\w+", text.lower()))


# ---------------------------------------------------------------- html -> markdown
def html_table_to_md(block: str) -> str:
    from markdownify import markdownify
    out = markdownify(block, heading_style="ATX", escape_underscores=False, escape_asterisks=False, escape_misc=False)
    return "\n".join(l.rstrip() for l in out.strip("\n").split("\n"))


def mask_code(line: str):
    saved = []
    def sub(m):
        saved.append(m.group(0))
        return f"\x00{len(saved) - 1}\x00"
    return INLINE_CODE.sub(sub, line), saved


def unmask(line: str, saved) -> str:
    return re.sub(r"\x00(\d+)\x00", lambda m: saved[int(m.group(1))], line)


def convert_line(line: str) -> str:
    if CODE_LIKE.search(line):
        return line
    line, saved = mask_code(line)
    line = re.sub(r"""<img\s+[^>]*?src=["']([^"']+)["'][^>]*?>""",
                  lambda m: "![" + (re.search(r"""alt=["']([^"']*)["']""", m.group(0)) or [None, ""])[1] + f"]({m.group(1)})", line, flags=re.I)
    line = re.sub(r"""<a\s+[^>]*?href=["']([^"']+)["'][^>]*>(.*?)</a>""",
                  lambda m: "[" + (re.sub(r'<[^>]+>', '', m.group(2)).strip() or m.group(1)).replace("[", "\\[").replace("]", "\\]") + f"]({m.group(1)})", line, flags=re.I)
    line = re.sub(r"<(b|strong)>\s*([^<*]+?)\s*</\1>", r"**\2**", line, flags=re.I)
    line = re.sub(r"<(i|em)>\s*([^<*]+?)\s*</\1>", r"*\2*", line, flags=re.I)
    m = re.match(r"^(\s*)<li>(.*)</li>\s*$", line, re.I)
    if m:
        line = f"{m.group(1)}- {m.group(2).strip()}"
    return unmask(line, saved)


def convert_html(body: str) -> str:
    states, _ = fence_states(body.split("\n"))
    out, i = [], 0
    while i < len(states):
        ln, code = states[i]
        if code:
            out.append(ln)
            i += 1
            continue
        if re.match(r"^\s*<table\b", ln, re.I):
            j = i
            while j < len(states) and not re.search(r"</table>", states[j][0], re.I):
                j += 1
            block = "\n".join(l for l, _ in states[i:j + 1])
            if j < len(states) and not CODE_LIKE.search(block.replace("<svg", "")):
                out.extend(["", *html_table_to_md(block).split("\n"), ""])
                i = j + 1
                continue
        if re.match(r"^\s*</?(ul|ol)>\s*$", ln, re.I):
            i += 1
            continue
        new = convert_line(ln)
        if not new.lstrip().startswith("|") and re.search(r"<br\s*/?>", new, re.I) and not CODE_LIKE.search(new):
            indent = re.match(r"^\s*", new).group(0) + ("  " if re.match(r"^\s*([-*+]|\d+[.)])\s", new) else "")
            parts = re.split(r"\s*<br\s*/?>\s*", new, flags=re.I)
            parts = [p for p in parts if p.strip()] or [""]
            new = ("  \n" + indent).join(parts)
        out.append(new)
        i += 1
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text)


# ---------------------------------------------------------------- ascii art
def art_like(ln: str) -> bool:
    s = ln.strip()
    if len(s.replace(" ", "")) < 6:
        return False
    if re.match(r"^([-*+]|\d+[.)])\s|^\||^>|^\[|^<|^#{1,6}\s+\w|^!\[|^---|^===", s) or "](" in s or "http" in s:
        return False
    n = len(s.replace(" ", ""))
    alnum = sum(c.isalnum() for c in s)
    return alnum / n <= 0.35


def wrap_ascii(body: str) -> tuple[str, int]:
    states, _ = fence_states(body.split("\n"))
    lines = [l for l, _ in states]
    codes = [c for _, c in states]
    like = [(not codes[k]) and art_like(lines[k]) for k in range(len(lines))]
    runs, k = [], 0
    while k < len(lines):
        if like[k]:
            start, end, count, j = k, k, 1, k + 1
            while j < len(lines):
                if like[j]:
                    end, count, j = j, count + 1, j + 1
                elif not lines[j].strip() and j + 1 < len(lines) and like[j + 1] and not codes[j]:
                    j += 1
                else:
                    break
            if count >= 3:
                runs.append((start, end))
            k = end + 1
        else:
            k += 1
    for start, end in reversed(runs):
        lines[end + 1:end + 1] = ["```"]
        lines[start:start] = ["```text"]
    return "\n".join(lines), len(runs)


# ---------------------------------------------------------------- descriptions
def better_description(pg: Page) -> str:
    states, _ = fence_states(pg.body.split("\n"))
    link_texts, plain_lines, images, hosts = [], [], 0, []
    for ln, code in states:
        if code or SOURCE_COMMENT.match(ln) or HEADING.match(ln):
            continue
        ln = ln.replace("\ufeff", "")
        images += len(re.findall(r"!\[[^\]]*\]\(", ln))
        for m in re.finditer(r"(?<!!)\[([^\]]{3,400})\]\(", ln):
            t = plain(m.group(1))
            hm = re.match(r"https?://(?:www\.)?([^/\s:?#]+)", m.group(1).strip())
            if hm:
                if hm.group(1) not in hosts:
                    hosts.append(hm.group(1))
                continue
            if t and len(t) <= 60 and t not in link_texts and t.lower() not in {"name", "view all updates"}:
                link_texts.append(t)
        t = re.sub(r"^[-*+>\s]+", "", plain(ln)).strip()
        if len(re.findall(r"[A-Za-z]", t)) >= 3 and not t.lower().startswith("published on") and not t.lower().startswith("tag:"):
            plain_lines.append(t)
    if len(link_texts) >= 5:
        first = ", ".join(link_texts[:5])
        more = len(link_texts) - 5
        return f"Links to {first}" + (f" and {more} more." if more else ".")
    if len(hosts) >= 5:
        more = len(hosts) - 5
        return "Links to " + ", ".join(hosts[:5]) + (f" and {more} more sites." if more else ".")
    if plain_lines:
        picked = []
        for t in plain_lines[:10]:
            picked.append(t)
            if len("; ".join(picked)) >= 40 and len(picked) >= 3:
                break
        text = "; ".join(picked)
        if len(text) >= 25 and len(re.findall(r"[A-Za-z]", text)) >= 0.6 * len(text):
            return (text if len(text) <= 160 else text[:157].rsplit(" ", 1)[0] + "...") + ("" if text.endswith((".", "...")) else ".")
    title = pg.fm.get("title", pg.stem)
    if images >= 3:
        return f"A gallery of {images} saved images for {title}."
    return f"Notes on {title}."


def main() -> int:
    ap = argparse.ArgumentParser(description="Polish the wiki pages.")
    ap.add_argument("--wiki", default="wiki")
    ap.add_argument("--exclusions", default="exclusions")
    ap.add_argument("--redact-email", action="append", default=[])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    started = datetime.now()
    wiki = Path(args.wiki)
    log = {"written": [], "skipped_done": [], "skipped_purpose": [], "errors": [], "warnings": []}
    removed: dict[Path, list] = {}
    html_pages, art_pages, desc_changes = [], [], []
    pages_n = 0
    try:
        for p in sorted(wiki.rglob("*.md")):
            if p.relative_to(wiki).as_posix() == "log.md":
                log["skipped_purpose"].append((str(p), "history log"))
                continue
            try:
                pg = Page(p, p.read_text(encoding="utf-8"))
                pages_n += 1
                before = pg.body
                notes: list[tuple[str, str]] = []
                lines = pg.body.split("\n")

                # 1a. the exported note's own frontmatter, written as a ```yaml block right after the source comment.
                # Housekeeping keys (title, tags, ...) are logged in the exclusions file; keys that carry information
                # (author, source, published, ...) are kept as a short bullet list.
                pre, k = [], 0
                while k < len(lines):
                    if re.match(r"^```ya?ml\s*$", lines[k]):
                        end = next((j for j in range(k + 1, min(len(lines), k + 40)) if lines[j].strip() == "```"), None)
                        inner = lines[k + 1:end] if end else []
                        if end and inner and re.match(r"^(title|tags|aliases|description|date|created|updated|author|source|published|category|type)\s*:", inner[0]) \
                                and all(re.match(r"^([\w -]+:.*|\s+- .*|\s*)$", l) for l in inner):
                            for l in lines[k:end + 1]:
                                notes.append(("embedded metadata block from the exported note", l))
                            keep = []
                            for l in inner:
                                m = re.match(r"^(author|source|published|url|link|from)\s*:\s*(\S.*)$", l)
                                if m:
                                    keep.append(f"- **{m.group(1)}:** {m.group(2).strip()}")
                            if keep:
                                pre.extend(keep + [""])
                                notes.append(("kept as a bullet list (information from the exported note's metadata)", "; ".join(keep)))
                            k = end + 1
                            continue
                    pre.append(lines[k])
                    k += 1
                lines = pre

                # 1b. metadata blocks and file-name headings
                states, _ = fence_states(lines)
                k, out = 0, []
                while k < len(states):
                    ln, code = states[k]
                    if not code and ln.strip() == "-" * 3:
                        end = next((j for j in range(k + 1, min(len(states), k + 12)) if states[j][0].strip() == "-" * 3 and not states[j][1]), None)
                        inner = [l for l, _ in states[k + 1:end]] if end else []
                        if end and inner and all(re.match(r"^[\w -]+:", l) for l in inner) and any(l.startswith("created_at:") for l in inner):
                            for l, _ in states[k:end + 1]:
                                notes.append(("embedded metadata block from the exported note", l))
                            k = end + 1
                            continue
                    if not code and p.stem.startswith("short-notes"):
                        m = HEADING.match(ln)
                        if m and re.fullmatch(r"[^\s].*?\.md", m.group(2).strip()) and not re.search(r"\s\.md$", m.group(2)):
                            notes.append(("file name used as a heading (the .md was dropped)", ln))
                            ln = ln.rstrip()[:-3].rstrip()
                    out.append(ln)
                    k += 1
                pg.body = "\n".join(out)

                # 2. private strings; escaped wikilinks
                states, _ = fence_states(pg.body.split("\n"))
                new_lines = []
                for ln, code in states:
                    new = ln
                    for em in args.redact_email:
                        new = re.sub(re.escape(em), "(removed)", new, flags=re.I)
                    new = TOKEN_RE.sub(r"\1(removed)", new)
                    if new != ln:
                        notes.append(("private email address or access token replaced with (removed)", ln))
                    if not code and "\\[\\[" in new:
                        masked, saved = mask_code(new)
                        plain_link = ESCAPED_WIKILINK.sub(lambda m: re.split(r"\\?\|", m.group(1))[-1].strip() or m.group(1), masked)
                        unlinked = unmask(plain_link, saved)
                        if unlinked != new:
                            notes.append(("escaped Obsidian link to a note outside the wiki turned into plain text", ln))
                            new = unlinked
                    new_lines.append(new)
                pg.body = "\n".join(new_lines)

                # 3. html
                converted = convert_html(pg.body)
                if re.sub(r"\s+", "", converted) != re.sub(r"\s+", "", pg.body):
                    old_t, new_t = tokens(pg.body), tokens(converted)
                    short = sum(((old_t - new_t)).values())
                    if short:
                        log["warnings"].append((str(p), f"html left as it was: {short} words or addresses would have been lost"))
                    else:
                        pg.body = converted
                        html_pages.append(p.as_posix())

                # 4. ascii art
                wrapped, n = wrap_ascii(pg.body)
                if n:
                    pg.body = wrapped
                    art_pages.append((p.as_posix(), n))

                # 5. description
                if re.match(r"^Notes on .*\.( \d+ links\.)?$", str(pg.fm.get("description", ""))) and pg.category not in ("hub", "index"):
                    new_d = better_description(pg)
                    if new_d != pg.fm["description"]:
                        desc_changes.append((p.as_posix(), pg.fm["description"], new_d))
                        pg.fm["description"] = new_d

                if pg.body != before or notes or desc_changes and desc_changes[-1][0] == p.as_posix():
                    pg.body = re.sub(r"\n{3,}", "\n\n", pg.body).strip("\n") + "\n"
                    pg.fm["word-count"] = words(pg.body)
                    removed[p] = notes
                    if not args.dry_run:
                        p.write_text(pg.render(), encoding="utf-8")
                    log["written"].append((str(p), "rewritten"))
                else:
                    log["skipped_done"].append(str(p))
            except Exception as exc:
                log["errors"].append((str(p), f"{type(exc).__name__}: {exc}"))

        report = [f"# Polish {date.today().isoformat()}\n", "Everything removed or replaced by `polish_notes.py`, verbatim.\n",
                  "## Duplicate pages removed\n", "(none)\n", "## HTML converted\n"]
        report += [f"- `{h}`" for h in html_pages] or ["(none)"]
        report += ["", "## ASCII art put in code blocks\n"] + ([f"- `{h}`: {n} block(s)" for h, n in art_pages] or ["(none)"])
        report += ["", "## Descriptions rewritten\n"] + ([f"- `{h}`: {a} -> {b}" for h, a, b in desc_changes] or ["(none)"])
        report += ["", "## Lines removed, by page\n"]
        for p, notes in sorted(removed.items(), key=lambda t: str(t[0])):
            if notes:
                report.append(f"### `{p.as_posix()}`\n")
                report += [f"- [{why}] {ln}" for why, ln in notes]
                report.append("")
        if not args.dry_run:
            ex = Path(args.exclusions)
            ex.mkdir(parents=True, exist_ok=True)
            (ex / f"polish-{date.today().isoformat()}.md").write_text("\n".join(report) + "\n", encoding="utf-8")
        print(f"{len(html_pages)} pages with html converted, {len(art_pages)} with ascii art wrapped, {len(desc_changes)} descriptions, "
              f"{sum(len(n) for n in removed.values())} lines removed or replaced")
    except Exception as exc:
        log["errors"].append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    L = log
    out = [
        "polish_notes results log", f"Run started : {started.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Run finished: {finished.strftime('%Y-%m-%d %H:%M:%S')}  (duration {str(finished - started).split('.')[0]})",
        f"Input       : {args.wiki}", f"Output      : {args.wiki} (and {args.exclusions}/polish-{date.today().isoformat()}.md)" + ("  [dry run: nothing written]" if args.dry_run else ""), "",
        "SUMMARY", f"  Pages found                          : {pages_n}", f"  Written this run                     : {len(L['written'])}",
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


if __name__ == "__main__":
    sys.exit(main())
