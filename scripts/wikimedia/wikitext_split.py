#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
wikitext_split.py - split a merged wikitext file into one Markdown file per content type.

What it does:
- Reads a "merged files" text file where each source file sits between
  <name.txt> ... </name.txt> marker lines (the markers are not content).
- Cuts every source file into units (one line, or a multi-line construct such as a
  table, an unclosed template, a <pre> block, an HTML comment, a <div>, or a JS
  block), then sorts each unit by type: userboxes, topicons, templates (by kind),
  html, tables, css layouts, images, links (by kind), javascript, wikitext
  snippets, prose, headings, categories, magic words, html comments.
- Writes the text VERBATIM inside fenced code blocks, so Obsidian does not turn
  [[wikitext links]] into notes. Concepts and tags go in frontmatter properties.
- Identical runs that appear in more than one source file are written once, with
  an "also in" list of every place they came from.
- Anything not written to a type file (marker lines, blank lines) goes to
  99_exclusions.md, so nothing is dropped silently.
- VERIFIES its own output: re-reads the written Markdown files and checks that
  every block equals the matching source lines character for character, and that
  every source line is written, excluded, or reported. Any mismatch is an error
  and the run exits with status 1.
- Writes results-log-{timestamp}.txt in the current folder every run (summary,
  then lists for written, skipped, errors, warnings).

Usage:
    uv run scripts/wikimedia/wikitext_split.py merged_files.txt
    uv run scripts/wikimedia/wikitext_split.py merged_files.txt --output wiki-split
"""

import argparse
import re
import sys
from collections import OrderedDict, defaultdict
from datetime import datetime
from pathlib import Path

MARKER_RE = re.compile(r"^</?([^<>\s]+\.[A-Za-z0-9]+)>\s*$")
MAX_UNIT_LINES = 120  # safety stop for a construct that never closes
WARN_UNIT_LINES = 40  # report units longer than this

# (file number, key, title, concepts)
CATEGORY_FILES = OrderedDict([
    ("userboxes", ("01", "Userboxes", ["userbox", "userbox wrapper", "mentor and adopter boxes"])),
    ("topicons", ("02", "Topicons", ["topicon", "status icons"])),
    ("templates", ("03", "Templates by kind", ["template", "layout template", "notice and widget boxes"])),
    ("html", ("04", "HTML", ["html", "div", "span", "inline style"])),
    ("tables", ("05", "Tables", ["wikitable", "barnstar", "navigation bar"])),
    ("css-layouts", ("06", "CSS layouts", ["css grid", "inline css", "homepage layout"])),
    ("images", ("07", "Images and media", ["file", "image", "media"])),
    ("links", ("08", "Links", ["internal link", "external link", "user subpage", "category link"])),
    ("javascript", ("09", "JavaScript and user scripts", ["common.js", "importScript", "user script"])),
    ("snippets", ("10", "Wikitext snippets", ["nowiki", "code example", "how-to"])),
    ("prose", ("11", "Prose and text", ["about me", "notes", "suggestions"])),
    ("headings", ("12", "Headings", ["heading", "section title"])),
    ("categories", ("13", "Category tags", ["category", "wikipedians category"])),
    ("magic", ("14", "Magic words and parser functions", ["magic word", "parser function", "DISPLAYTITLE"])),
    ("comments", ("15", "HTML comments", ["html comment", "commented-out code"])),
    ("other", ("16", "Other", ["unclassified"])),
])

# --------------------------------------------------------------------------
# Template name sets (matched on the lowercased name, 'template:' removed)
# --------------------------------------------------------------------------

LAYOUT = {"collapse top", "collapse bottom", "cot", "cob", "collapse", "collapse/sandbox", "clear", "-",
          "div col", "div col end", "hidden begin", "hidden end", "columns-list", "center", "smaller",
          "small", "nbsp", "·", "nowrap", "mono"}
HELPERS = {"tl", "tlx", "tlp", "seealso", "see", "details", "cat", "convert", "rp", "u", "sic", "notatypo",
           "distinguish", "tnavbar", "navigation", "navbox generic", "archivebox", "archive box"}
CHECKMARKS = {"yes check", "fail", "qmark", "ok", "done"}
QUOTES = {"cquote", "quote"}
WIDGETS = {"busy", "vandalism information", "centralized discussion", "signpost-subscription", "totd",
           "totd3", "cent", "statustop", "recent afds", "wikipedia ads", "pending changes backlog-defcon",
           "afc status", "arbcomopentasks", "rfpp/codes", "done/see also", "committed identity",
           "userpage blue border", "emoji", "emoji/gallery", "user toolbox", "in the news",
           "wikipedia:list of administrators/stat table", "wikipedia:birthday committee/calendar/today",
           "wikipedia:administrators' newsletter/subscription-box", "user:cyberpower678/rfx report",
           "stb", "wikibreak2", "user:david kernow/template:wikibreak2", "wikicat"}
NOT_USERBOX = {"vandalism information", "user toolbox", "user-orcp"}
UB_EXACT = {"userboxtop", "userboxbottom", "userbox", "time userbox", "adopter", "mentee",
            "master editor ii userbox"}
TOPICON_EXTRA = {"rollbacker"}


def norm_name(name: str) -> str:
    n = name.strip().replace("_", " ")
    n = re.sub(r"^:?template:", "", n, flags=re.I)
    return re.sub(r"\s+", " ", n).strip().lower()


def is_ub_name(n: str) -> bool:
    if n in NOT_USERBOX:
        return False
    if n in UB_EXACT or "userbox" in n or "ubx" in n or n.endswith("/userbox"):
        return True
    if n.startswith("user ") or n == "user":
        return True
    return False


def is_topicon(n: str) -> bool:
    return n.endswith("topicon") or n in TOPICON_EXTRA


def template_kind(n: str) -> str:
    if n.startswith(("#", "displaytitle", "fullurl", "graph:", "gender:", "basepagename", "current")):
        return "Parser functions and magic-word templates"
    if "twa/badge" in n:
        return "Badges and awards"
    if n in QUOTES:
        return "Quotes"
    if n in LAYOUT:
        return "Layout and collapse"
    if n in CHECKMARKS:
        return "Check marks and status marks"
    if n in HELPERS:
        return "Documentation and markup helpers"
    if n in WIDGETS:
        return "Notices, widgets and status boxes"
    if n.startswith("wikipedia ") or n in {"style wide", "yosemite national park"}:
        return "Navigation and policy boxes"
    return "Other templates"


# --------------------------------------------------------------------------
# Unit scanning
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"<!--|-->|<pre[^>]*>|</pre>|<nowiki>|</nowiki>|<div\b[^>]*>|</div>|\{\{|\}\}|^\s*\{\||\|\}(?!\})",
    re.I,
)


class State:
    def __init__(self):
        self.brace = 0
        self.table = 0
        self.div = 0
        self.comment = False
        self.pre = False
        self.nowiki = False

    def closed(self) -> bool:
        return not (self.brace or self.table or self.div or self.comment or self.pre or self.nowiki)

    def feed(self, line: str) -> None:
        for m in TOKEN_RE.finditer(line):
            tok = m.group(0).lower()
            if self.comment:
                if tok == "-->":
                    self.comment = False
                continue
            if self.pre:
                if tok == "</pre>":
                    self.pre = False
                continue
            if self.nowiki:
                if tok == "</nowiki>":
                    self.nowiki = False
                continue
            if tok == "<!--":
                self.comment = True
            elif tok.startswith("<pre"):
                self.pre = True
            elif tok == "<nowiki>":
                self.nowiki = True
            elif tok.startswith("<div"):
                self.div += 1
            elif tok == "</div>":
                self.div = max(0, self.div - 1)
            elif tok == "{{":
                self.brace += 1
            elif tok == "}}":
                self.brace = max(0, self.brace - 1)
            elif tok.lstrip().startswith("{|"):
                self.table += 1
            elif tok == "|}":
                self.table = max(0, self.table - 1)


def scan_units(lines):
    """Yield (start, end, kind) with 0-based inclusive indexes.
    kind is 'marker', 'blank' or 'unit'."""
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            yield i, i, "blank"
            i += 1
            continue
        stripped = line.strip()
        # JS blocks that span several lines
        if re.match(r"^var\s+\w+\s*=\s*\[\s*$", stripped):
            j = i + 1
            while j < n and not re.match(r"^\];\s*$", lines[j].strip()):
                j += 1
            end = min(j, n - 1)
            yield i, end, "unit"
            i = end + 1
            continue
        if stripped.startswith("mw.loader.using("):
            j = i + 1
            while j < n and not re.match(r"^\}\);\s*$", lines[j].strip()):
                j += 1
            end = min(j, n - 1)
            yield i, end, "unit"
            i = end + 1
            continue
        st = State()
        j = i
        while True:
            st.feed(lines[j])
            if st.closed() or j + 1 >= n or j - i + 1 >= MAX_UNIT_LINES:
                break
            j += 1
        yield i, j, "unit"
        i = j + 1


# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------

def top_level_templates(s: str):
    """Return (names_of_top_level_templates, leftover_text_outside_templates, all_nested_names)."""
    names, nested, leftover = [], [], []
    depth, start, last = 0, 0, 0
    for m in re.finditer(r"(?<!\{)\{\{(?!\{)|\}\}(?!\})", s):
        if m.group(0) == "{{":
            if depth == 0:
                leftover.append(s[last:m.start()])
                start = m.start()
            depth += 1
        else:
            if depth > 0:
                depth -= 1
                if depth == 0:
                    last = m.end()
                    inner = s[start + 2:m.end() - 2]
                    names.append(re.split(r"\|", inner, maxsplit=1)[0])
    leftover.append(s[last:])
    for m in re.finditer(r"(?<!\{)\{\{(?!\{)\s*([^|{}]+?)\s*(?:\||\}\})", s):
        nested.append(m.group(1))
    return names, "".join(leftover), nested


def link_sub(body: str) -> str:
    b = body.lstrip()
    if re.match(r"^\[\[\s*https?:", b) or re.match(r"^\[?\s*https?:", b) or re.match(r"^\[https?:", b) \
            or re.match(r"^https?://", b):
        return "External links (URLs)"
    m = re.match(r"^\[\[\s*:?\s*([^|\]]*)", b)
    target = (m.group(1) if m else "").strip()
    low = target.lower()
    if low.startswith("category:"):
        return "Category links"
    if low.startswith("special:") or low.startswith("toolforge:") or low.startswith("xtools:"):
        return "Special pages and tool links"
    if low.startswith("user:") or low.startswith("user_talk:") or low.startswith("user talk:") or target.startswith("/"):
        return "User pages and subpages"
    if re.match(r"^(wikipedia|wp|help|template|portal|commons|meta|w|talk|wikipedia talk):", low):
        return "Project, help and template pages"
    return "Article links"


def classify(text: str, ctx: dict):
    """Return (main, sub) for a unit's text."""
    first = text.split("\n", 1)[0]
    s = text.lstrip()
    sline = first.strip()

    # --- JavaScript ---
    if re.match(r"^(var\s+\w+|mw\.loader|//|/\*)", sline) or \
            re.match(r"^[*#:]*\s*(\{\{[^{}]*\}\})?\s*import(Skript|Script)\(", sline):
        return "javascript", "User-script imports and code"

    # --- comments and magic ---
    if s.startswith("<!--"):
        return "comments", "Commented-out code"
    if re.match(r"^(__[A-Z]+__|\{\{DISPLAYTITLE|\{\{#)", s):
        return "magic", "Magic words and parser functions"

    # --- tables ---
    if s.startswith("{|"):
        if re.search(r"display:\s*(grid|flex)|grid-template", text):
            return "css-layouts", "CSS grid and flex tables"
        if "Barnstar" in text:
            return "tables", "Barnstars"
        if "Graph:PageViews" in text:
            return "tables", "Page-view stats (Graph:PageViews)"
        if "Crystal" in text and "link=" in text:
            return "tables", "Navigation bars with icons"
        if re.search(r"\{\{[Uu]serbox|\{\{ userbox", text) or "usercategory" in text:
            return "userboxes", "Userbox tables"
        return "tables", "Other tables"

    # --- categories, images, headings ---
    if re.match(r"^\[\[Category:", s, re.I):
        return "categories", "Category tags"
    if re.match(r"^\[\[(File|Image):", s, re.I):
        return "images", "Image and media lines"
    if re.match(r"^={2,}[^=].*={2,}\s*$", sline) or re.match(r"^'{2,5}[^'].*[^'\s]'{2,5}\s*$", sline):
        return "headings", "Headings and bold labels"

    # --- code examples ---
    if "<code>" in text or "<nowiki>" in text or "<pre" in text:
        if re.match(r"^<pre", s, re.I):
            return "html", "pre"
        return "snippets", "Wikitext snippets"

    # --- userbox zone and pure templates ---
    body = re.sub(r"^[*#:;]+\s*", "", s)
    if body.startswith("{{") or re.match(r"^\s*\{\{", body):
        names, leftover, nested = top_level_templates(body)
        leftover_clean = re.sub(r"[\s.,;]+", "", leftover)
        low_names = [norm_name(x) for x in names]
        all_low = [norm_name(x) for x in nested]
        if names and not leftover_clean:
            if all(is_topicon(n) for n in low_names):
                return "topicons", "Topicons"
            if ctx["in_userbox"] and not all(n in NOT_USERBOX for n in low_names):
                return "userboxes", "Userboxes"
            if all(is_ub_name(n) for n in low_names):
                return "userboxes", "Userboxes"
            # wrapper template around userboxes (e.g. Collapse/sandbox)
            if len(all_low) > 1 and sum(is_ub_name(n) for n in all_low) * 2 >= len(all_low):
                return "userboxes", "Userboxes"
            # wrapper around a link list (e.g. columns-list)
            if "\n" in text and re.search(r"^[*#]\s*\[\[", text, re.M) and not re.search(r"\{\{[^{}]*\{\{", text):
                return "links", "Links inside layout wrappers"
            kinds = [template_kind(n) for n in low_names]
            return "templates", kinds[0]
        if names:
            # a template plus loose text/html
            low0 = low_names[0] if low_names else ""
            if re.match(r"^userbox", low0) or low0 == "userbox":
                return "userboxes", "Userboxes"
            return "templates", "Mixed template and text lines"

    # --- html-led lines ---
    m = re.match(r"^<(div|span|center|font|br|pre|table|small)\b", s, re.I)
    if m:
        return "html", m.group(1).lower()
    if re.match(r"^-{4,}\s*$", sline):
        return "html", "hr"
    if re.match(r"^<[a-z]+[^>]*>.*</[a-z]+>\s*$", sline, re.I) and not re.match(r"^<(u|s|b|i)\b", s, re.I):
        return "html", "other tags"

    # --- lists and links ---
    if re.match(r"^[*#:;]+", s):
        lb = re.sub(r"^[*#:;]+\s*", "", s)
        if re.match(r"^(\[\[|\[https?:|\[\s*https?:|https?://)", lb):
            return "links", link_sub(lb)
        if lb.strip() in ("", "new line"):
            return "prose", "Empty list items"
        return "prose", "Bulleted and numbered text"
    if re.match(r"^(\[\[|\[https?:|https?://)", s):
        return "links", link_sub(s)
    if text.startswith(" "):
        return "prose", "Preformatted lines (leading space)"
    return "prose", "Paragraphs"


# --------------------------------------------------------------------------
# Parsing the merged file
# --------------------------------------------------------------------------

def parse_merged(path: Path):
    """Return (raw_lines, files, outside). outside = lines between files. files[name] = (markers, inner_lines) where markers is
    [(merged_line_number, text), ...] and inner_lines excludes the marker lines."""
    raw = path.read_text(encoding="utf-8").split("\n")
    if raw and raw[-1] == "":
        raw.pop()
    files = OrderedDict()
    cur, buf, marks = None, [], []
    outside = []
    for idx, line in enumerate(raw):
        m = MARKER_RE.match(line)
        if m and cur is None and not line.strip().startswith("</"):
            cur, buf, marks = m.group(1), [], [(idx + 1, line)]
            continue
        if m and cur is not None and line.strip().startswith("</") and m.group(1) == cur:
            marks.append((idx + 1, line))
            files[cur] = (marks, buf)
            cur, buf, marks = None, [], []
            continue
        if cur is not None:
            buf.append(line)
        else:
            outside.append((idx + 1, line))
    if cur is not None:  # file without a closing marker
        files[cur] = (marks, buf)
    return raw, files, outside


def heading_text(sline: str) -> str:
    t = re.sub(r"[=']+", "", sline).strip()
    return re.sub(r"[\[\]{}]", "", t)[:80]


def build_runs(fname, lines):
    """Return (runs, excluded) for one source file.
    run = dict(main, sub, start, end, section); excluded = list of (start,end,kind)."""
    units, excluded, warnings = [], [], []
    ctx = {"in_userbox": False}
    section = ""
    for start, end, kind in scan_units(lines):
        if kind != "unit":
            excluded.append((start, end, kind))
            continue
        text = "\n".join(lines[start:end + 1])
        if end - start + 1 > WARN_UNIT_LINES:
            warnings.append((f"{fname} L{start + 1}-{end + 1}",
                             f"long multi-line unit ({end - start + 1} lines) kept together"))
        if end - start + 1 >= MAX_UNIT_LINES:
            warnings.append((f"{fname} L{start + 1}-{end + 1}", "construct did not close; stopped at safety limit"))
        low = text.strip().lower()
        if re.match(r"^\{\{\s*userboxtop", low):
            ctx["in_userbox"] = True
        main, sub = classify(text, ctx)
        if re.match(r"^\{\{\s*userboxbottom", low):
            ctx["in_userbox"] = False
        if main == "headings":
            section = heading_text(text.strip().split("\n")[0])
        units.append({"main": main, "sub": sub, "start": start, "end": end, "section": section})
    # merge contiguous units (only blank lines between) with the same type
    runs = []
    for u in units:
        if runs:
            p = runs[-1]
            between_blank = all(not lines[k].strip() for k in range(p["end"] + 1, u["start"]))
            if p["main"] == u["main"] and p["sub"] == u["sub"] and between_blank and u["main"] != "headings":
                p["end"] = u["end"]
                continue
        runs.append(dict(u))
    return runs, excluded, warnings


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def fence_for(text: str) -> str:
    longest = max([len(m.group(0)) for m in re.finditer(r"`+", text)] or [0])
    return "`" * max(3, longest + 1)


def line_range(a: int, b: int) -> str:
    return f"L{a + 1}" if a == b else f"L{a + 1}–{b + 1}"


REF_RE = re.compile(r"^\*\*Source:\*\* (?P<refs>.+)$")


def write_outputs(out_dir: Path, source_name: str, groups):
    """groups: main -> OrderedDict sub -> OrderedDict (text) -> dict(refs=[(file,a,b)], section)."""
    written_files = []
    for main, (num, title, concepts) in CATEGORY_FILES.items():
        subs = groups.get(main)
        if not subs:
            continue
        n_blocks = sum(len(v) for v in subs.values())
        fm = ["---", f"title: {title}", "type: wikitext-split", f"source: {source_name}",
              "concepts:"] + [f"  - {c}" for c in concepts] + \
             ["tags:", "  - wikipedia", "  - wikitext", f"  - {main}", "---", ""]
        body = [f"# {title}", "",
                "Text inside the code blocks is verbatim from the source file. "
                "Each block lists where it came from; identical blocks found in several source files are written once.",
                "", f"Blocks: {n_blocks}", ""]
        for sub, blocks in subs.items():
            body += [f"## {sub}", ""]
            for text, info in blocks.items():
                refs = info["refs"]
                first = refs[0]
                ref_txt = f"{first[0]} {line_range(first[1], first[2])}"
                if len(refs) > 1:
                    ref_txt += " | also in: " + "; ".join(f"{r[0]} {line_range(r[1], r[2])}" for r in refs[1:])
                body.append(f"**Source:** {ref_txt}")
                if info["section"]:
                    body.append(f"**Section:** {info['section']}")
                body.append("")
                fence = fence_for(text)
                body += [fence + "wikitext", text, fence, ""]
        path = out_dir / f"{num}_{main}.md"
        path.write_text("\n".join(fm + body), encoding="utf-8")
        written_files.append(path)
    return written_files


def write_exclusions(out_dir: Path, source_name: str, per_file_excl, files, outside):
    lines = ["---", "title: Exclusions", "type: wikitext-split", f"source: {source_name}",
             "concepts:", "  - exclusions", "  - left out", "tags:", "  - wikipedia", "  - wikitext", "---", "",
             "# Exclusions", "",
             "Everything from the source file that was NOT written to a type file. "
             "Nothing else was left out: every other source line is in one of the type files. "
             "Line numbers (L) are the line numbers inside each original file; marker lines show the merged-file line number.",
             ""]
    for fname, excl in per_file_excl.items():
        markers, _src = files[fname]
        blanks = [(a, b) for a, b, k in excl if k == "blank"]
        n_blank = sum(b - a + 1 for a, b in blanks)
        lines += [f"## {fname}", "", f"- Marker lines: {len(markers)}",
                  f"- Blank lines outside blocks: {n_blank}", ""]
        lines += ["Marker lines (file boundaries added by the merge):", "", "```"]
        lines += [f"merged line {n}: {t}" for n, t in markers]
        lines += ["```", ""]
        if blanks:
            ranges = ", ".join(line_range(a, b) for a, b in blanks)
            lines += ["Blank lines (whitespace only):", "", ranges, ""]
    lines += ["## Between files", "",
              f"Lines outside any <name> ... </name> pair: {len(outside)}", ""]
    if outside:
        lines += ["```"] + [f"merged line {n}: {t!r}" for n, t in outside] + ["```", ""]
    path = out_dir / "99_exclusions.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_index(out_dir: Path, source_name: str, groups, totals, files_order):
    lines = ["---", "title: Wikitext split index", "type: wikitext-split", f"source: {source_name}",
             "concepts:", "  - index", "  - wikitext types", "tags:", "  - wikipedia", "  - wikitext", "---", "",
             "# Wikitext split index", "",
             f"Source: {source_name}", "",
             "Source files in the merged input: " + ", ".join(files_order), "",
             "| File | Type | Blocks | Source lines |", "| --- | --- | ---: | ---: |"]
    for main, (num, title, _c) in CATEGORY_FILES.items():
        subs = groups.get(main)
        if not subs:
            continue
        nb = sum(len(v) for v in subs.values())
        lines.append(f"| {num}_{main}.md | {title} | {nb} | {totals['lines'].get(main, 0)} |")
    lines += ["| 99_exclusions.md | Exclusions (markers, blank lines) | - | "
              f"{totals['excluded']} |", ""]
    lines += ["## Template kinds found", ""]
    kinds = groups.get("templates", {})
    for sub, blocks in kinds.items():
        lines.append(f"- {sub}: {len(blocks)} block(s)")
    lines += ["", "Template kinds are assigned from the template name (a few, such as Rollbacker, by position "
              "among topicons). Names not recognised land in Other templates.", ""]
    path = out_dir / "00_index.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# Verification (re-reads what was written)
# --------------------------------------------------------------------------

def parse_ref_string(refs: str):
    out = []
    for part in refs.split(" | also in: ")[0].split(" | also in: "):
        pass
    first, _, rest = refs.partition(" | also in: ")
    items = [first] + ([x for x in rest.split("; ")] if rest else [])
    for it in items:
        m = re.match(r"^(?P<f>\S+) L(?P<a>\d+)(?:–(?P<b>\d+))?$", it.strip())
        if not m:
            raise ValueError(f"cannot parse source reference: {it!r}")
        a = int(m.group("a"))
        b = int(m.group("b") or a)
        out.append((m.group("f"), a - 1, b - 1))
    return out


def verify_outputs(out_dir: Path, files, per_file_excl):
    """Return (errors, covered) after re-reading every written type file."""
    errors = []
    covered = {f: defaultdict(int) for f in files}
    n_blocks = 0
    for path in sorted(out_dir.glob("[0-9][0-9]_*.md")):
        if path.name.startswith("00_") or path.name.startswith("99_"):
            continue
        text = path.read_text(encoding="utf-8")
        lines = text.split("\n")
        i = 0
        while i < len(lines):
            m = REF_RE.match(lines[i])
            if not m:
                i += 1
                continue
            try:
                refs = parse_ref_string(m.group("refs"))
            except ValueError as e:
                errors.append((path.name, str(e)))
                i += 1
                continue
            j = i + 1
            while j < len(lines) and not re.match(r"^(`{3,})wikitext$", lines[j]):
                j += 1
            if j >= len(lines):
                errors.append((path.name, f"no code block after source line {i + 1}"))
                break
            fence = re.match(r"^(`{3,})wikitext$", lines[j]).group(1)
            k = j + 1
            while k < len(lines) and lines[k] != fence:
                k += 1
            block = "\n".join(lines[j + 1:k])
            n_blocks += 1
            for fname, a, b in refs:
                if fname not in files:
                    errors.append((path.name, f"unknown source file {fname}"))
                    continue
                src = "\n".join(files[fname][1][a:b + 1])
                if src != block:
                    errors.append((f"{path.name} {fname} L{a + 1}-{b + 1}", "block text differs from source lines"))
                for ln in range(a, b + 1):
                    covered[fname][ln] += 1
            i = k + 1
    # every line: covered by blocks, or excluded
    for fname, (_marks, src_lines) in files.items():
        excl_lines = set()
        for a, b, _k in per_file_excl[fname]:
            excl_lines.update(range(a, b + 1))
        for ln in range(len(src_lines)):
            c = covered[fname].get(ln, 0)
            if ln in excl_lines and c:
                # blank lines inside a run are written AND counted as excluded only if not in a run
                errors.append((f"{fname} L{ln + 1}", "line is both written and excluded"))
            if ln not in excl_lines and c == 0:
                errors.append((f"{fname} L{ln + 1}", "line is neither written nor excluded"))
    return errors, n_blocks


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def write_results_log(log_path, meta, written, skipped, errors, warnings):
    L = ["wikitext_split results log",
         f"Run started : {meta['started'].strftime('%Y-%m-%d %H:%M:%S')}",
         f"Run finished: {meta['finished'].strftime('%Y-%m-%d %H:%M:%S')}  (duration {meta['duration']:.1f}s)",
         f"Input file  : {meta['input']}",
         f"Output dir  : {meta['output']}",
         "",
         "SUMMARY (counted in source lines)",
         f"  Total source lines                    : {meta['total']}",
         f"  Written this run                      : {meta['written']}",
         f"  Already done (skipped)                : 0",
         f"  Skipped on purpose (markers, blanks)  : {meta['skipped']}",
         f"  Errors                                : {len(errors)}",
         f"  Warnings                              : {len(warnings)}",
         ""]
    L += [f"SUCCESSFUL: WRITTEN ({len(written)} source files)"]
    L += [f"  {a}\n    {b}" for a, b in written] or ["  (none)"]
    L += ["", "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT (0)", "  (none)"]
    L += ["", f"SKIPPED ON PURPOSE: MARKER LINES AND BLANK LINES ({len(skipped)} source files)"]
    L += [f"  {a}\n    {b}" for a, b in skipped] or ["  (none)"]
    L += ["", f"ERRORS ({len(errors)})"]
    L += [f"  {a}\n    {b}" for a, b in errors] or ["  (none)"]
    L += ["", f"WARNINGS ({len(warnings)})"]
    L += [f"  {a}\n    {b}" for a, b in warnings] or ["  (none)"]
    L.append("")
    log_path.write_text("\n".join(L), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Split a merged wikitext file into one Markdown file per type.")
    ap.add_argument("input", help="merged text file with <name.ext> ... </name.ext> markers")
    ap.add_argument("--output", default="wiki-split", help="output folder (default: wiki-split)")
    args = ap.parse_args()

    started = datetime.now()
    in_path, out_dir = Path(args.input), Path(args.output)
    errors, warnings, written, skipped = [], [], [], []
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")

    if not in_path.exists():
        print(f"Input file not found: {in_path}", file=sys.stderr)
        sys.exit(1)
    out_dir.mkdir(parents=True, exist_ok=True)

    raw, files, outside = parse_merged(in_path)
    groups = OrderedDict()  # main -> sub -> text -> info
    per_file_excl = OrderedDict()
    totals = {"lines": defaultdict(int), "excluded": 0}
    written_lines = skipped_lines = 0
    for n, t in outside:
        if t.strip():
            errors.append((f"merged line {n}", f"text outside any file markers was not written: {t[:60]!r}"))

    for fname, (_marks, lines) in files.items():
        try:
            runs, excl, warns = build_runs(fname, lines)
            warnings += warns
        except Exception as e:  # one file failing never stops the run
            errors.append((fname, f"could not be split: {e}"))
            per_file_excl[fname] = []
            continue
        per_file_excl[fname] = []
        # blank lines inside a run are part of the run, not exclusions
        run_lines = set()
        for r in runs:
            run_lines.update(range(r["start"], r["end"] + 1))
        for a, b, k in excl:
            if a in run_lines:
                continue
            per_file_excl[fname].append((a, b, k))
        n_excl = sum(b - a + 1 for a, b, _k in per_file_excl[fname])
        totals["excluded"] += n_excl + len(_marks)
        for r in runs:
            text = "\n".join(lines[r["start"]:r["end"] + 1])
            sub_map = groups.setdefault(r["main"], OrderedDict()).setdefault(r["sub"], OrderedDict())
            info = sub_map.setdefault(text, {"refs": [], "section": r["section"]})
            info["refs"].append((fname, r["start"], r["end"]))
            totals["lines"][r["main"]] += r["end"] - r["start"] + 1
        n_written = len(run_lines)
        written_lines += n_written
        skipped_lines += n_excl
        cats = sorted({r["main"] for r in runs})
        written.append((f"{fname} ({len(lines)} lines)",
                        f"{n_written} lines in {len(runs)} runs; types: {', '.join(cats)}"))
        n_markers = len(_marks)
        skipped.append((fname, f"{n_markers} marker lines, {n_excl} blank lines outside blocks"))

    # stable sub order inside each main category: as first seen
    write_outputs(out_dir, in_path.name, groups)
    totals["excluded"] += len(outside)
    write_exclusions(out_dir, in_path.name, per_file_excl, files, outside)
    write_index(out_dir, in_path.name, groups, totals, list(files.keys()))

    v_errors, n_blocks = verify_outputs(out_dir, files, per_file_excl)
    errors += v_errors

    finished = datetime.now()
    total_lines = len(raw)
    meta = {"started": started, "finished": finished, "duration": (finished - started).total_seconds(),
            "input": str(in_path), "output": str(out_dir), "total": total_lines,
            "written": written_lines, "skipped": skipped_lines + sum(len(v[0]) for v in files.values()) + len(outside)}
    write_results_log(log_path, meta, written, skipped, errors, warnings)

    print(f"Source files : {len(files)}   lines: {total_lines}")
    print(f"Written lines: {written_lines}   excluded lines: {skipped_lines}   unique blocks verified: {n_blocks}")
    print(f"Errors: {len(errors)}   warnings: {len(warnings)}")
    print(f"Output folder: {out_dir}")
    print(f"Results log  : {log_path.resolve()}")
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
