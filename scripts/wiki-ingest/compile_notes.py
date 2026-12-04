#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdownify", "beautifulsoup4"]
# ///
"""
compile_notes.py - Build Obsidian topic notes from raw files, following a TOML spec.

What it does:
- Reads one or more topic specs (TOML). A spec names the note (title, category,
  tags, concepts, description, info, related notes) and lists sections; each
  section lists the raw files whose text goes into it, plus optional intro text
  that I wrote by hand.
- Copies each file's text VERBATIM into the note under its own heading. HTML
  files are converted to Markdown (links and text are kept). Source frontmatter
  that only holds export boilerplate (title, date, draft, created_at...) is
  stripped and recorded in the exclusions file, never silently dropped. Source
  frontmatter with real metadata (tags, source, author...) stays in the note as
  a yaml block under the file's heading.
- For HTML sources it also keeps tags the converter would drop (script, iframe,
  meta, style, forms...) in an appendix code block at the end of the file section,
  keeps Substack data-attrs JSON there too, gives links with no visible text their URL as
  text, and records the DOCTYPE line in the exclusions file.
- Demotes headings inside included files so they nest under the section.
- Escapes any [[ ]] found inside source text, so it does not become an Obsidian
  link to a concept note. Only the note's own [[related]] links are real links.
- Writes wiki/<slug>.md with frontmatter: title, date generated, tags, info,
  category, description, concepts, sources (file and line ranges).
- Writes ONE exclusions file per run (exclusions/<timestamp>-<slugs>.md) listing
  every file left out of a note (with its reason) and every stripped
  frontmatter block.
- With --assign (and optionally --dedupe), also places files that no spec lists:
  an assignments table maps path patterns to notes (see wiki_assign.py), redundant
  copies from duplicates.csv are skipped, and page dumps meant for the links CSV
  are left out. Everything skipped is listed in the exclusions file. A file that no
  rule matches is an error, so nothing is silently left behind.
- Updates wiki/index.md (adds missing lines) and appends to wiki/log.md.
- Skips a note whose output already exists and whose spec is unchanged (spec
  hash stored in the note's frontmatter) BEFORE doing any work; --force redoes it.
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped and errors, plus warnings. The log is
  written even if every spec fails; a failure in one spec never stops the run.

Usage:
    uv run scripts/wiki-ingest/compile_notes.py topics/small-web-and-indie-web.toml
    uv run scripts/wiki-ingest/compile_notes.py topics/*.toml --raw raw --wiki wiki --exclusions exclusions
    uv run scripts/wiki-ingest/compile_notes.py topics/music-and-listening.toml --force
    uv run scripts/wiki-ingest/compile_notes.py topics/*.toml --assign topics/batch2-assignments.tsv --dedupe inventory-2/duplicates.csv

Spec example:
    slug = "music-and-listening"
    title = "Music and listening"
    category = "reference"
    tags = ["music", "tools"]
    concepts = ["scrobbling"]
    description = "What the document is."
    info = "When to use it."
    related = ["rss-and-feeds"]          # becomes [[wikilinks]] to other notes
    caveats = ["Anything ambiguous."]    # optional
    [[section]]
    heading = "Tools"
    intro = "Optional hand-written text."
    files = ["quartz/kb/tools/music.md", {path = "x.md", lines = "10-40", heading = "Title"}]
    [[exclude]]
    path = "pagecord_x.md"
    reason = "Near-duplicate of x.md"
    keep_text = true                     # optional: copy the excluded text into the exclusions file
"""

import argparse
import hashlib
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path

HTML_TAG_RE = re.compile(r"<(p|ul|ol|li|h[1-6]|div|a|br|pre|table|span)\b", re.I)
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def is_html_heavy(text: str) -> bool:
    """True when the file is an HTML export: it starts with a tag and has several tags.
    Markdown files that merely contain a few HTML tags are left untouched."""
    return text.lstrip().startswith("<") and len(HTML_TAG_RE.findall(text)) >= 3


def split_frontmatter(text: str):
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    return (m.group(0), text[m.end():]) if m else ("", text)


BOILERPLATE_KEYS = {"title", "date", "draft", "created_at", "updated_at", "pinned", "layout", "type"}


def is_boilerplate_frontmatter(fm: str) -> bool:
    """True when the frontmatter only holds export boilerplate (title, date, draft...).
    Anything else (tags, source, author, description...) is real metadata and is kept."""
    keys = set(re.findall(r"^([A-Za-z_][\w -]*):", fm, re.M))
    return not (keys - BOILERPLATE_KEYS)


DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>", re.I)
from wiki_assign import RAW_TAGS  # noqa: E402  (shared with verify_notes.py)


def prepare_html(text: str, stripped: list, path: str) -> str:
    """Make HTML safe to convert without losing anything the converter would drop:
    - the DOCTYPE line is recorded in the exclusions file;
    - HTML comments, tags the converter ignores (script, iframe, meta...) and URLs in attributes it drops
      (style, srcset...) are kept in an appendix code block;
    - links with no visible text get their URL as text."""
    from bs4 import BeautifulSoup
    for m in DOCTYPE_RE.findall(text):
        stripped.append((path, m))
    text = DOCTYPE_RE.sub("", text)
    # <https://example.com> written as plain text would be parsed as a tag and mangled.
    text = re.sub(r"<(https?://[^>\s]+)>", r"&lt;\1&gt;", text)
    soup = BeautifulSoup(text, "html.parser")
    # Both kinds of kept markup go in an appendix at the end, so the visible text keeps its order.
    embedded = [t["data-attrs"] for t in soup.find_all(attrs={"data-attrs": True})]
    kept_markup = []
    from bs4 import Comment
    for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
        kept_markup.append(f"<!--{comment}-->")
        comment.extract()
    for tag in soup.find_all(RAW_TAGS):
        if tag.parent is None or any(p.name in RAW_TAGS for p in tag.parents):
            continue  # nested inside a tag that is already kept
        kept_markup.append(str(tag))
        tag.decompose()
    for tag in soup.find_all(True):
        # URLs in attributes the converter drops (style="background: url(...)", srcset...).
        for attr, val in list(tag.attrs.items()):
            if (tag.name == "a" and attr == "href") or (tag.name == "img" and attr == "src") or attr == "data-attrs":
                continue
            val = " ".join(val) if isinstance(val, list) else str(val)
            if re.search(r"https?://", val):
                kept_markup.append(f'<{tag.name} {attr}="{val}">')
    for title, items in (("Markup kept from the source (tags the Markdown converter drops)", kept_markup),
                         ("Embedded data (data-attrs of Substack embeds, one per line)", embedded)):
        if items:
            head = soup.new_tag("h3")
            head.string = title
            pre = soup.new_tag("pre")
            code = soup.new_tag("code")
            code.string = "\n".join(items)
            pre.append(code)
            soup.append(head)
            soup.append(pre)
    for a in soup.find_all("a", href=True):
        # Only external links; empty #anchors (line numbers in code blocks) stay empty.
        if re.match(r"(https?|ftp|mailto):", a["href"], re.I) and not a.get_text(strip=True) and not a.find("img"):
            a.string = a["href"]
    return str(soup)


def to_markdown(text: str, stripped=None, path: str = "") -> str:
    if not is_html_heavy(text):
        return text
    from markdownify import markdownify
    text = prepare_html(text, stripped if stripped is not None else [], path)
    # Per-letter emphasis (</em><em>) is merged so a word is not split into italic fragments.
    text = re.sub(r"</(em|strong|i|b)>\s*<\1(\s[^>]*)?>", "", text, flags=re.I)
    # Escaping is off so URLs and names with _ or * stay exactly as in the source.
    return markdownify(text, heading_style="ATX", bullets="-",
                       escape_underscores=False, escape_asterisks=False, escape_misc=False)


def demote_headings(body: str, floor: int = 4) -> str:
    """Shift headings so the shallowest one sits at level `floor` (default ####)."""
    lines, in_fence, levels = body.split("\n"), False, []
    for ln in lines:
        if FENCE_RE.match(ln):
            in_fence = not in_fence
        elif not in_fence and (m := re.match(r"^(#{1,6})\s", ln)):
            levels.append(len(m.group(1)))
    if not levels:
        return body
    shift = floor - min(levels)
    if shift <= 0:
        return body
    out, in_fence = [], False
    for ln in lines:
        if FENCE_RE.match(ln):
            in_fence = not in_fence
        elif not in_fence and (m := re.match(r"^(#{1,6})\s+(.*)$", ln)):
            level = len(m.group(1)) + shift
            ln = f"{'#' * min(level, 6)} {m.group(2)}"
        out.append(ln)
    return "\n".join(out)


def escape_wikilinks(body: str) -> str:
    """Source text such as [[terminally online]] would become an Obsidian link to a
    concept note. Escape the brackets (outside code fences) so no concept notes are implied."""
    out, in_fence = [], False
    for ln in body.split("\n"):
        if FENCE_RE.match(ln):
            in_fence = not in_fence
        elif not in_fence and "[[" in ln:
            ln = ln.replace("[[", "\\[\\[").replace("]]", "\\]\\]")
        out.append(ln)
    return "\n".join(out)


def yaml_list(items) -> str:
    return "[" + ", ".join(str(i) for i in items) + "]"


def yaml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_note(spec: dict, raw: Path, spec_hash: str, today: str, stripped: list, warnings: list):
    sources, body = [], []
    for sec in spec.get("section", []):
        body.append(f"## {sec['heading']}\n")
        if sec.get("intro"):
            body.append(sec["intro"].strip() + "\n")
        for entry in sec.get("files", []):
            entry = {"path": entry} if isinstance(entry, str) else entry
            path = raw / entry["path"]
            text = path.read_text(encoding="utf-8")
            total = text.count("\n") + 1
            fm, rest = split_frontmatter(text)
            offset = fm.count("\n")
            fm_kept = bool(fm) and not is_boilerplate_frontmatter(fm)
            if fm and not fm_kept:
                stripped.append((entry["path"], fm.rstrip()))
            lo, hi = 1 + offset, total
            if "lines" in entry:
                a, b = (int(x) for x in entry["lines"].split("-"))
                rest = "\n".join(text.split("\n")[a - 1:b])
                lo, hi = a, min(b, total)
            if not rest.strip():
                warnings.append((entry["path"], "no text after stripping frontmatter"))
                continue
            sources.append(f"{entry['path']} (lines {lo}-{hi})")
            heading = entry.get("heading") or Path(entry["path"]).stem
            body.append(f"### {heading}\n")
            body.append(f"<!-- source: {entry['path']} lines {lo}-{hi} -->\n")
            converted = to_markdown(rest, stripped, entry["path"])
            if fm_kept:
                # Real metadata (tags, source, author...) stays in the note, as a yaml block.
                converted = "```yaml\n" + fm.strip().strip("-").strip("\n") + "\n```\n\n" + converted
            body.append(demote_headings(escape_wikilinks(converted)).strip("\n") + "\n")
    links = ", ".join(f"[[{r}]]" for r in spec.get("related", []))
    head = [
        "---",
        f"title: {yaml_str(spec['title'])}",
        f"date generated: {today}",
        f"tags: {yaml_list(spec['tags'])}",
        f"info: {yaml_str(spec['info'])}",
        f"category: {spec['category']}",
        f"description: {yaml_str(spec['description'])}",
        f"concepts: {yaml_list(yaml_str(c) for c in spec.get('concepts', []))}",
        "sources:",
        *[f"  - {yaml_str(s)}" for s in sources],
        f"spec-hash: {spec_hash}",
        "---",
        "",
        f"# {spec['title']}",
        "",
        spec["description"],
        "",
    ]
    tail = []
    if spec.get("caveats"):
        tail += ["## Caveats", ""] + [f"- {c}" for c in spec["caveats"]] + [""]
    if links:
        tail += ["## Related", "", links, ""]
    return "\n".join(head + body + tail), sources


def write_exclusions(path: Path, stamp: str, excluded: list, stripped: list):
    lines = [f"# Exclusions: run {stamp}", "", f"## Files left out of a note ({len(excluded)})", ""]
    for slug, p, reason, kept in excluded:
        lines += [f"- `{p}` (topic: {slug})", f"  - Reason: {reason}"]
        if kept:
            lines += ["", "  Full text kept here:", "", "  ````text", *["  " + k for k in kept.split("\n")], "  ````", ""]
    if not excluded:
        lines.append("(none)")
    lines += ["", f"## Stripped source frontmatter ({len(stripped)})", ""]
    for p, fm in stripped:
        lines += [f"### {p}", "", "```yaml", fm, "```", ""]
    if not stripped:
        lines.append("(none)")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_results_log(log_path, meta, written, skipped_done, skipped_purpose, errors, warnings):
    lines = [
        "compile_notes results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Specs       : {', '.join(meta['specs'])}",
        f"Raw folder  : {meta['raw']}",
        f"Output      : {meta['wiki']} (notes), {meta['exclusions']} (exclusions file: {meta['excl_file']})",
        f"Force mode  : {meta['force']}",
        "",
        "SUMMARY",
        f"  Specs total                          : {meta['total']}",
        f"  Notes written this run               : {len(written)}",
        f"  Skipped (already in output)          : {len(skipped_done)}",
        f"  Skipped on purpose (files excluded)  : {len(skipped_purpose)}",
        f"  Errors                               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {s}\n    {d}" for s, d in written] or ["  (none)"]
    lines += ["", f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_done)})"]
    lines += [f"  {s}" for s in skipped_done] or ["  (none)"]
    lines += ["", f"SKIPPED ON PURPOSE: FILES EXCLUDED FROM A NOTE ({len(skipped_purpose)})"]
    lines += [f"  {p}\n    {why}" for p, why in skipped_purpose] or ["  (none)"]
    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {s}\n    {e}" for s, e in errors] or ["  (none)"]
    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {s}\n    {w}" for s, w in warnings] or ["  (none)"]
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Compile topic notes from TOML specs.")
    ap.add_argument("specs", nargs="+", help="topic spec files (.toml)")
    ap.add_argument("--raw", default="raw")
    ap.add_argument("--wiki", default="wiki")
    ap.add_argument("--exclusions", default="exclusions")
    ap.add_argument("--force", action="store_true", help="rebuild notes whose spec is unchanged")
    ap.add_argument("--assign", help="assignments table (pattern | slug | heading) for files not listed in the specs")
    ap.add_argument("--dedupe", help="duplicates.csv from inventory.py; redundant copies in --new are skipped")
    ap.add_argument("--new", nargs="+", default=["llm-raw-1", "llm-raw-3"], help="folders under --raw covered by --assign")
    args = ap.parse_args()

    started = datetime.now()
    stamp = started.strftime("%Y-%m-%d_%H%M%S")
    today = started.strftime("%Y-%m-%d")
    raw, wiki, excl_dir = Path(args.raw), Path(args.wiki), Path(args.exclusions)
    log_path = Path(f"results-log-{stamp}.txt")
    written, skipped_done, skipped_purpose, errors, warnings = [], [], [], [], []
    excluded, stripped, slugs = [], [], []

    expansion, handled = None, set()
    if args.assign:
        try:
            import wiki_assign
            rules = wiki_assign.load_rules(args.assign)
            redundant = wiki_assign.load_redundant(args.dedupe, args.new) if args.dedupe else {}
            expansion = wiki_assign.expand(raw, rules, redundant, args.new)
            for path, kept, kind, sim in expansion["redundant"]:
                text = ""
                if kind == "near":  # near-duplicates may hold lines the kept copy lacks, so keep their text
                    text = to_markdown(split_frontmatter((raw / path).read_text(encoding="utf-8"))[1], stripped, path).strip("\n")
                excluded.append(("assigned", path, f"Redundant copy ({kind}, similarity {sim}) of {kept}.", text))
                skipped_purpose.append((path, f"redundant copy of {kept}"))
            for path, reason, keep in expansion["excluded"]:
                text = ""
                if keep:
                    text = to_markdown(split_frontmatter((raw / path).read_text(encoding="utf-8"))[1], stripped, path).strip("\n")
                excluded.append(("assigned", path, reason, text))
                skipped_purpose.append((path, reason))
            for path in expansion["csv"]:
                excluded.append(("assigned", path, "Page dump: its rows are in the links master CSV (links_to_csv.py).", ""))
                skipped_purpose.append((path, "goes to the links master CSV"))
            for path in expansion["binary"]:
                excluded.append(("assigned", path, "Not a text file; not converted.", ""))
                warnings.append((path, "not a text file; not converted"))
            for path in expansion["unassigned"]:
                errors.append((path, "no assignment rule matches this file"))
        except Exception as exc:
            errors.append(("(assignments)", f"{type(exc).__name__}: {exc}"))

    for spec_path in args.specs:
        slug = Path(spec_path).stem
        try:
            raw_spec = Path(spec_path).read_bytes()
            spec = tomllib.loads(raw_spec.decode("utf-8"))
            slug = spec.get("slug", slug)
            handled.add(slug)
            extra = []
            if expansion and slug in expansion["by_slug"]:
                for heading, paths in expansion["by_slug"][slug].items():
                    extra.append({"heading": heading, "files": [
                        {"path": pth, "heading": Path(pth).with_suffix("").as_posix().split("/", 1)[1]} for pth in paths]})
                spec["section"] = list(spec.get("section", [])) + extra
            sig = raw_spec + repr(extra).encode("utf-8")
            spec_hash = hashlib.sha256(sig).hexdigest()[:16]
            out = wiki / f"{slug}.md"
            for ex in spec.get("exclude", []):
                kept = ""
                if ex.get("keep_text"):
                    body_text = split_frontmatter((raw / ex["path"]).read_text(encoding="utf-8"))[1]
                    kept = to_markdown(body_text, stripped, ex["path"]).strip("\n")
                excluded.append((slug, ex["path"], ex["reason"], kept))
                skipped_purpose.append((ex["path"], f"{slug}: {ex['reason']}"))
            if out.exists() and not args.force and f"spec-hash: {spec_hash}" in out.read_text(encoding="utf-8"):
                skipped_done.append(slug)
                continue
            slugs.append(slug)
            warnings_for = []
            note, sources = build_note(spec, raw, spec_hash, today, stripped, warnings_for)
            warnings += [(f"{slug}: {p}", w) for p, w in warnings_for]
            wiki.mkdir(parents=True, exist_ok=True)
            out.write_text(note, encoding="utf-8")
            written.append((slug, f"{len(sources)} source files, {len(note.split())} words"))
            index = wiki / "index.md"
            line = f"- [[{slug}]]: {spec['description']}"
            itext = index.read_text(encoding="utf-8") if index.exists() else ""
            if f"[[{slug}]]" not in itext:
                index.write_text(itext.rstrip("\n").replace("_No pages yet._", "").rstrip("\n") + f"\n\n{line}\n", encoding="utf-8")
            with (wiki / "log.md").open("a", encoding="utf-8") as f:
                f.write(f"\n## [{today}] ingest | {spec['title']}\n\nCompiled {len(sources)} source files into [[{slug}]].\n")
        except Exception as exc:  # one bad spec never stops the run
            errors.append((slug, f"{type(exc).__name__}: {exc}"))

    if expansion:
        for slug in expansion["by_slug"]:
            if slug not in handled:
                errors.append((slug, "the assignments table names this note but no spec for it was given"))

    excl_file = "(none written)"
    try:
        if excluded or stripped:
            excl_dir.mkdir(parents=True, exist_ok=True)
            label = "+".join(slugs) if 0 < len(slugs) <= 3 else (f"{len(slugs)}-topics" if slugs else "run")
            excl_path = excl_dir / f"{stamp}-{label}.md"
            write_exclusions(excl_path, stamp, excluded, stripped)
            excl_file = str(excl_path)
    except Exception as exc:
        errors.append(("(exclusions file)", f"{type(exc).__name__}: {exc}"))

    finished = datetime.now()
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
            "duration": str(finished - started).split(".")[0], "specs": args.specs, "raw": str(raw),
            "wiki": str(wiki), "exclusions": str(excl_dir), "excl_file": excl_file,
            "force": args.force, "total": len(args.specs)}
    write_results_log(log_path, meta, written, skipped_done, skipped_purpose, errors, warnings)
    print(f"Wrote {len(written)} notes, skipped {len(skipped_done)} done, {len(skipped_purpose)} files excluded, {len(errors)} errors")
    print(f"Exclusions file: {excl_file}")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
