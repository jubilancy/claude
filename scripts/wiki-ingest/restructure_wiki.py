#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""
restructure_wiki.py - Split the wiki's big notes into one note per source file, file them in topic folders, add full frontmatter.

What it does:
- Reads the flat notes in --old (the compiled wiki) and a map file (--map, TOML) that gives each
  old note an area folder and a short name. Every source file inside an old note (the parts
  marked "<!-- source: ... -->") becomes its own note: wiki/<area>/<topic>/<slug>.md.
- Topic folder = the old note's short name plus its section heading (two levels: area/topic).
- Text is moved, not rewritten. Heading levels are shifted so each note starts at "##".
- Files of 15,000 words or fewer that are plain link lists (no headings, one link or item per
  line, 25 items or more, at least two sites with 4 or more items) are regrouped: items are
  grouped by site, with everything else under "Miscellaneous" in its original order. No line
  is changed or dropped. Files that already have headings or labels are left as they are.
- Files over 15,000 words are split at their existing headings into parts of about that size,
  kept in order, never regrouped.
- Files of 300 words or fewer (--tiny) are collected into "short notes" pages, one per section.
- Topic folders with fewer than 3 pages (--min-folder) are folded into the largest folder of the
  same old note, so there are no folders of one or two notes.
- Frontmatter on every note: title, description, info, category, tags, concepts,
  date generated, date, source-set, sources, aliases, related, word-count. Tags come from a
  controlled vocabulary (written to data/tag-vocabulary.txt).
- Each old note becomes a hub page (area/<old-slug>.md) that keeps its own description,
  caveats and related list and links to its children. Each folder and area gets an index.md.
- Every page gets `draft: true` (Quartz leaves draft pages out of the published site) unless
  --published is given. Use publish_notes.py to flip chosen pages to `draft: false`.
- Skips an old note whose hub already exists in --new BEFORE doing any work (--force redoes).
- Writes results-log-{timestamp}.txt in the current folder every run, with separate lists for
  written, skipped and errors, plus warnings. The log is written even if every note fails;
  one bad note never stops the run.

Usage:
    uv run scripts/wiki-ingest/restructure_wiki.py --old old-wiki --new wiki --map topics/restructure-map.toml --topics topics --assign topics/batch2-assignments.tsv
    uv run scripts/wiki-ingest/restructure_wiki.py --old old-wiki --new wiki --map topics/restructure-map.toml --no-regroup
    uv run scripts/wiki-ingest/restructure_wiki.py --old old-wiki --new wiki --map topics/restructure-map.toml --force
"""

import argparse
import collections
import json
import re
import sys
import tomllib
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

FENCE_RE = re.compile(r"^\s*(```|~~~)")
HEAD_RE = re.compile(r"^(#{1,6})\s+(.*)$")
URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
CATEGORIES = ["guide", "cheat-sheet", "prompt", "article", "glossary", "link-list", "list", "journal", "reference", "hub", "index"]
STOP = set("""the and for with from that this your you are was were not but can use how what why who all any one two more most
into about over under than then them they their there here also have has had will would should could just only very
com www http https org net html page pages site sites list lists link links best free top new guide guides tool tools
app apps web online get make way ways like using used need needs may might each other some such our out its it's""".split())
LABELS = {
    "guide": "Guide", "cheat-sheet": "Cheat sheet", "prompt": "Prompt", "article": "Saved article", "glossary": "Word or term list",
    "link-list": "Link list", "list": "List", "journal": "Personal notes", "reference": "Reference notes",
}
INFO = {
    "guide": "Use when you want the owner's steps or setup notes on this subject.",
    "cheat-sheet": "Use when you need a quick reminder of commands or syntax.",
    "prompt": "Use when you want to reuse or adapt this saved prompt.",
    "article": "Use when you want the saved text without going back to the source site.",
    "glossary": "Use when you are looking for words, terms or definitions.",
    "link-list": "Use when you are browsing saved links on this subject.",
    "list": "Use when you want to scan the owner's saved items on this subject.",
    "journal": "Use when you are reviewing the owner's own plans, journal or personal lists.",
    "reference": "Use when you want the owner's saved reference notes on this subject.",
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def slugify(text: str, limit: int = 60) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"['\u2019]", "", text)
    text = re.sub(r"\b[0-9a-f]{20,}\b", " ", text)
    text = re.sub(r"\bcopy\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(text) > limit:
        cut = text[:limit]
        text = cut[:cut.rfind("-")] if "-" in cut[10:] else cut
    return text.strip("-") or "note"


def clean_title(raw: str) -> str:
    raw = raw.strip().split("/")[-1]
    raw = re.sub(r"\.(md|txt|html|mdx|astro)$", "", raw)
    raw = re.sub(r"\b[0-9a-f]{20,}\b", "", raw)
    raw = re.sub(r"\s+copy\b", "", raw, flags=re.I)
    if " " not in raw:
        raw = raw.replace("_", " ").replace("-", " ")
    return re.sub(r"\s+", " ", raw).strip() or "Untitled"


def q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def qlist(items) -> str:
    return "[" + ", ".join(q(str(i)) for i in items) + "]"


def words(text: str) -> int:
    return len(text.split())


def shift_headings(body: str, floor: int) -> str:
    """Shift heading levels so the shallowest sits at `floor`; clamp at 6. Text is untouched."""
    lines, in_fence, levels = body.split("\n"), False, []
    for ln in lines:
        if FENCE_RE.match(ln):
            in_fence = not in_fence
        elif not in_fence and (m := HEAD_RE.match(ln)):
            levels.append(len(m.group(1)))
    if not levels:
        return body
    shift = floor - min(levels)
    if shift == 0:
        return body
    out, in_fence = [], False
    for ln in lines:
        if FENCE_RE.match(ln):
            in_fence = not in_fence
        elif not in_fence and (m := HEAD_RE.match(ln)):
            ln = f"{'#' * max(1, min(6, len(m.group(1)) + shift))} {m.group(2)}"
        out.append(ln)
    return "\n".join(out)


def load_valid_sections(topics_dir: str, assign_path: str):
    """Section headings each old note was built with (from its spec and the assignments table).
    Only these exact `## ` lines count as structure, so code fences in a file's text never confuse the parser."""
    out = collections.defaultdict(set)
    for f in Path(topics_dir).glob("*.toml"):
        spec = tomllib.loads(f.read_text(encoding="utf-8"))
        for sec in spec.get("section", []):
            out[spec.get("slug", f.stem)].add(sec["heading"])
    if assign_path and Path(assign_path).exists():
        for line in Path(assign_path).read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                parts = [x.strip() for x in line.split("|")]
                if len(parts) >= 3 and parts[1] not in ("EXCLUDE", "EXCLUDE-TEXT", "CSV"):
                    out[parts[1]].add("|".join(parts[2:]).strip())
    return out


def split_structure(text: str, valid_sections=()):
    """Split an old note into frontmatter, head lines, sections (with units) and tail blocks.
    Structure is recognised by exact markers, never by code-fence state:
      - `## <heading>` where heading is one of valid_sections, or Caveats / Related
      - `### <title>`, a blank line, then `<!-- source: path lines a-b -->`"""
    fm_m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    fm, rest = (fm_m.group(1), text[fm_m.end():]) if fm_m else ("", text)
    lines = rest.split("\n")
    valid = set(valid_sections) | {"Caveats", "Related"}
    head, sections, tails = [], [], []
    cur_sec, cur_unit, cur_tail = None, None, None

    def close_unit():
        nonlocal cur_unit
        if cur_unit is not None and cur_sec is not None:
            cur_sec["units"].append(cur_unit)
        cur_unit = None

    n = len(lines)
    for i, ln in enumerate(lines):
        m = re.match(r"^(##|###) (.+?)\s*$", ln)
        if m and m.group(1) == "##" and m.group(2) in valid and (i == 0 or not lines[i - 1].strip()):
            close_unit()
            title = m.group(2)
            if title in ("Caveats", "Related") and title not in valid_sections:
                cur_sec, cur_tail = None, {"heading": ln, "lines": []}
                tails.append(cur_tail)
            else:
                cur_tail = None
                cur_sec = {"heading": title, "intro": [], "units": []}
                sections.append(cur_sec)
            continue
        if (m and m.group(1) == "###" and cur_sec is not None and i + 2 < n and not lines[i + 1].strip()
                and lines[i + 2].startswith("<!-- source: ")):
            close_unit()
            sm = re.match(r"<!-- source: (.+?) lines (\d+)-(\d+) -->$", lines[i + 2].strip())
            cur_unit = {"title_raw": m.group(2).strip(), "src": f"{sm.group(1)} (lines {sm.group(2)}-{sm.group(3)})" if sm else None,
                        "path": sm.group(1) if sm else "", "lines": [], "skip": 2}
            continue
        if cur_unit is not None:
            if cur_unit.get("skip", 0) > 0:
                cur_unit["skip"] -= 1  # the blank line and the source comment after the heading
                continue
            cur_unit["lines"].append(ln)
        elif cur_tail is not None:
            cur_tail["lines"].append(ln)
        elif cur_sec is not None:
            cur_sec["intro"].append(ln)
        else:
            head.append(ln)
    close_unit()
    for u in (u for s_ in sections for u in s_["units"]):
        u.pop("skip", None)
        while u["lines"] and not u["lines"][-1].strip():
            u["lines"].pop()
        while u["lines"] and not u["lines"][0].strip():
            u["lines"].pop(0)
    return fm, head, sections, tails


def fm_value(fm: str, key: str):
    m = re.search(rf"^{key}:\s*(.+)$", fm, re.M)
    return m.group(1).strip() if m else ""


def parse_list(value: str):
    return [x.strip().strip('"') for x in value.strip("[]").split(",") if x.strip()]


# --------------------------------------------------------------------------
# unit classification, regrouping and splitting
# --------------------------------------------------------------------------

def stats(body: str):
    lines = [l for l in body.split("\n") if l.strip()]
    in_fence, heads, items, links, fences, tables = False, 0, 0, 0, 0, 0
    for ln in body.split("\n"):
        if FENCE_RE.match(ln):
            in_fence, fences = not in_fence, fences + 1
            continue
        if in_fence:
            continue
        if HEAD_RE.match(ln):
            heads += 1
        elif re.match(r"^\s*(?:[-*+]|\d+[.)])\s", ln) or "](" in ln:
            items += 1
        if "](" in ln or URL_RE.search(ln):
            links += 1
        if ln.lstrip().startswith("|"):
            tables += 1
    return {"lines": len(lines), "heads": heads, "items": items, "links": links, "fences": fences, "tables": tables}


def is_regroupable(body: str, st: dict, threshold: int) -> bool:
    n = words(body)
    return (n <= threshold and st["heads"] <= 1 and st["fences"] == 0 and st["tables"] == 0
            and st["items"] >= 25 and st["items"] >= 0.95 * max(1, st["lines"] - st["heads"]))


def domain_of(line: str) -> str:
    m = URL_RE.search(line)
    if not m:
        return ""
    host = urlparse(m.group(0)).netloc.lower()
    return re.sub(r"^www\.", "", host)


def regroup(body: str):
    """Group list lines by site (domains with 4 or more items); everything else stays in its
    original order under Miscellaneous. Lines are never changed. Returns None if not worth it."""
    lines = body.split("\n")
    head_lines = [l for l in lines if HEAD_RE.match(l)]
    items = [l for l in lines if l.strip() and not HEAD_RE.match(l)]
    doms = collections.Counter(domain_of(l) for l in items if domain_of(l))
    big = [d for d, c in doms.most_common() if c >= 4]
    covered = sum(doms[d] for d in big)
    if len(big) < 2 or covered < 0.4 * len(items):
        return None
    groups = collections.OrderedDict((d, []) for d in big)
    misc = []
    for l in items:
        d = domain_of(l)
        (groups[d] if d in groups else misc).append(l)
    out = list(head_lines) + [""] if head_lines else []
    for d, ls in groups.items():
        out += [f"## {d}", ""] + ls + [""]
    if misc:
        out += ["## Miscellaneous", ""] + misc + [""]
    return "\n".join(out).rstrip("\n")


def split_big(body: str, threshold: int):
    """Split at existing headings into parts of about `threshold` words, order kept."""
    lines = body.split("\n")
    in_fence, marks = False, []
    for i, ln in enumerate(lines):
        if FENCE_RE.match(ln):
            in_fence = not in_fence
        elif not in_fence and (m := HEAD_RE.match(ln)):
            marks.append((i, len(m.group(1)), m.group(2).strip()))
    level = None
    if marks:
        counts = collections.Counter(l for _, l, _ in marks)
        level = min(l for l, c in counts.items() if c >= 2) if any(c >= 2 for c in counts.values()) else min(counts)
    cuts = [i for i, l, _ in marks if l == level] if level else []
    bounds = sorted(set([0] + cuts + [len(lines)]))
    pieces = [(lines[a:b]) for a, b in zip(bounds, bounds[1:]) if lines[a:b]]
    parts, cur, cur_w = [], [], 0
    for pc in pieces:
        w = words("\n".join(pc))
        if cur and cur_w + w > threshold:
            parts.append(cur)
            cur, cur_w = [], 0
        if w > threshold * 1.5:  # one heading holds a huge block: cut it by lines
            chunk, cw = [], 0
            for ln in pc:
                chunk.append(ln)
                cw += len(ln.split())
                if cw >= threshold:
                    if cur:
                        parts.append(cur)
                        cur, cur_w = [], 0
                    parts.append(chunk)
                    chunk, cw = [], 0
            if chunk:
                cur, cur_w = chunk, cw
            continue
        cur += pc
        cur_w += w
    if cur:
        parts.append(cur)
    return ["\n".join(p).strip("\n") for p in parts if "\n".join(p).strip()]


def pick_category(topic_note: str, unit, st: dict, n_words: int) -> str:
    t, p = unit["title_raw"].lower(), unit.get("path", "").lower()
    if "cheat" in t:
        return "cheat-sheet"
    if "/llm/prompt/" in p or t.endswith("prompt"):
        return "prompt"
    if topic_note == "saved-wikipedia-articles":
        return "article"
    if topic_note == "site-planning-and-journal" and n_words > 3000:
        return "journal"
    if "/guides/" in p or re.search(r"\b(guide|how to|tutorial|setup|installation)\b", t):
        return "guide"
    if re.search(r"glossary|terms|dictionary|\bwords?\b|vocabulary|phrases", t):
        return "glossary"
    if st["links"] >= 20 and st["links"] >= 0.5 * max(1, st["lines"]):
        return "link-list"
    if st["items"] >= 10:
        return "list"
    return "reference"


# --------------------------------------------------------------------------
# main build
# --------------------------------------------------------------------------

def build(args, log):
    old_dir, new_dir = Path(args.old), Path(args.new)
    cfg = tomllib.loads(Path(args.map).read_text(encoding="utf-8"))
    today = datetime.now().strftime("%Y-%m-%d")
    notes = cfg["notes"]
    valid = load_valid_sections(args.topics, args.assign)
    parsed, tag_use = {}, collections.Counter()
    for slug in notes:
        path = old_dir / f"{slug}.md"
        if not path.exists():
            log["errors"].append((slug, "old note not found"))
            continue
        fm, head, sections, tails = split_structure(path.read_text(encoding="utf-8"), valid.get(slug, ()))
        parsed[slug] = (fm, head, sections, tails)
        for t in parse_list(fm_value(fm, "tags")):
            tag_use[t] += 1

    # ---- first pass: create the list of notes (units, parts, short-note groups) with folders and slugs
    used_slugs, plan = set(), []
    for slug, (fm, head, sections, tails) in parsed.items():
        area, short = notes[slug]["area"], notes[slug]["short"]
        for sec in sections:
            sec_name = re.sub(r"^Second batch:\s*", "", sec["heading"], flags=re.I)
            sec_slug = slugify(sec_name, 40)
            folder = f"{area}/{sec_slug if short in sec_slug else slugify(short + '-' + sec_slug, 48)}"
            tinies = []
            for u in sec["units"]:
                body = "\n".join(u["lines"])
                n = words(body)
                if not body.strip():
                    log["warnings"].append((u["title_raw"], f"{slug}: empty unit kept as a short note entry"))
                if n <= args.tiny:
                    tinies.append(u)
                    continue
                plan.append({"kind": "single", "note": slug, "section": sec["heading"], "folder": folder, "unit": u, "words": n})
            if tinies:
                plan.append({"kind": "short", "note": slug, "section": sec["heading"], "folder": folder, "units": tinies})
    # fold small folders into the largest folder of the same old note
    counts = collections.defaultdict(collections.Counter)
    for it in plan:
        counts[it["note"]][it["folder"]] += 1
    for note, c in counts.items():
        big = [f for f, n in c.items() if n >= args.min_folder]
        if not big:
            continue
        target = max(big, key=lambda f: c[f])
        for it in plan:
            if it["note"] == note and c[it["folder"]] < args.min_folder:
                it["folder"] = target
    return cfg, parsed, plan, today, tag_use


def write_all(args, log):
    cfg, parsed, plan, today, tag_use = build(args, log)
    new_dir = Path(args.new)
    notes = cfg["notes"]
    used_slugs: set[str] = {"index"}  # "index" is reserved for folder and area index pages
    index_children = collections.defaultdict(list)   # folder -> [(slug, title)]
    hub_children = collections.defaultdict(lambda: collections.defaultdict(list))  # note -> section -> [(slug,title)]
    folder_note = {}
    all_tags = collections.Counter()

    def unique(base: str, folder: str, short: str = "") -> str:
        s = base
        if s in used_slugs and short:
            s = f"{base}-{short}"[:70]
        n = 2
        while s in used_slugs:
            s, n = f"{base}-{n}", n + 1
        used_slugs.add(s)
        return s

    # keyword vocabulary: words found in titles of at least 6 notes
    title_words = collections.Counter()
    for item in plan:
        us = [item["unit"]] if item["kind"] == "single" else item["units"]
        for u in us:
            for w in set(re.findall(r"[a-z]{4,}", clean_title(u["title_raw"]).lower())):
                if w not in STOP:
                    title_words[w] += 1
    keyword_vocab = {w for w, c in title_words.most_common(30) if c >= 6}
    base_vocab = {t for t, _ in tag_use.most_common(30)}
    shorts = {notes[n]["short"] for n in parsed}
    areas = {notes[n]["area"] for n in parsed}
    vocab = base_vocab | keyword_vocab | shorts | areas | set(CATEGORIES)

    def tags_for(note: str, section: str, title: str, path: str, category: str):
        base = [t for t in parse_list(fm_value(parsed[note][0], "tags")) if t in base_vocab][:2]
        kw = [w for w in re.findall(r"[a-z]{4,}", (title + " " + path.replace("/", " ")).lower()) if w in keyword_vocab][:3]
        out = []
        for t in [notes[note]["short"], category] + base + kw + [notes[note]["area"]]:
            if t and t not in out:
                out.append(t)
        return out[:8]

    def frontmatter(fields: dict) -> str:
        lines = ["---"]
        for k, v in fields.items():
            lines.append(f"{k}: {qlist(v) if isinstance(v, list) else (q(v) if isinstance(v, str) else v)}")
        lines.append(f"draft: {'true' if args.draft else 'false'}")
        lines.append("---")
        return "\n".join(lines)

    def concepts_of(body: str, title: str):
        heads = [m.group(2).strip().strip("*# ") for ln in body.split("\n") if (m := HEAD_RE.match(ln))]
        out = []
        for h in [title] + heads:
            h = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h).strip()
            if h and h not in out and len(h) <= 70:
                out.append(h)
        return out[:8]

    def write_note(folder: str, slug: str, fields: dict, body: str):
        path = new_dir / folder / f"{slug}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(frontmatter(fields) + "\n\n" + body.strip("\n") + "\n", encoding="utf-8")

    # ---- write child notes
    for item in plan:
        note, folder, section = item["note"], item["folder"], item["section"]
        topic = folder.split("/")[-1]
        try:
            if item["kind"] == "short":
                units = item["units"]
                slug = unique(slugify(f"short-notes-{topic}"), folder, notes[note]["short"])
                sec_name = re.sub(r"^Second batch:\s*", "", section, flags=re.I)
                title = "Short notes: " + sec_name
                parts, srcs, concepts = [], [], []
                for u in units:
                    body = shift_headings("\n".join(u["lines"]), 3)
                    parts.append(f"## {clean_title(u['title_raw'])}\n\n<!-- source: {u['src']} -->\n\n{body}".rstrip())
                    srcs.append(u["src"] or "")
                    concepts.append(clean_title(u["title_raw"]))
                body = "\n\n".join(parts)
                n = words(body)
                fields = {
                    "title": title, "description": f"{len(units)} short notes of {args.tiny} words or fewer from {sec_name}.",
                    "info": "Use when you want the small notes that did not need a page of their own.",
                    "category": "reference", "tags": tags_for(note, section, title, "", "reference"), "concepts": concepts[:8],
                    "date generated": today, "date": today,
                    "source-set": "batch-2" if any((u.get("path") or "").startswith("llm-raw-") for u in units) else "batch-1",
                    "sources": srcs, "aliases": [], "related": [], "word-count": n}
                write_note(folder, slug, fields, body)
                index_children[folder].append((slug, title))
                hub_children[note][section].append((slug, title))
                all_tags.update(fields["tags"])
                log["written"].append((f"{folder}/{slug}.md", f"{len(units)} short notes"))
                continue
            u = item["unit"]
            raw_body = "\n".join(u["lines"])
            n = item["words"]
            st = stats(raw_body)
            title0 = clean_title(u["title_raw"])
            category = pick_category(note, u, st, n)
            pieces, regrouped = [raw_body], False
            if n > args.threshold:
                pieces = split_big(raw_body, args.threshold)
            elif args.regroup and is_regroupable(raw_body, st, args.threshold):
                grouped = regroup(raw_body)
                if grouped:
                    raw_body, regrouped = grouped, True
                    pieces = [raw_body]
            for k, piece in enumerate(pieces, 1):
                first_head = next((m.group(2).strip() for ln in piece.split("\n") if (m := HEAD_RE.match(ln))), "")
                title = title0 if len(pieces) == 1 else f"{title0} (part {k} of {len(pieces)})"
                base = slugify(title0 if len(pieces) == 1 else f"{title0} part {k}")
                slug = unique(base, folder, notes[note]["short"])
                body = shift_headings(piece, 2)
                body = f"<!-- source: {u['src']} -->\n\n{body}"
                pw = words(piece)
                pst = stats(piece)
                links = pst["links"]
                desc = f"{LABELS[category]} with {pw:,} words" + (f" and {links:,} link" + ("" if links == 1 else "s") if links else "")
                if first_head:
                    head_text = re.sub(r"[*_`]", "", first_head)[:60]
                    desc += "; opens with \"" + head_text + "\""
                if len(pieces) > 1:
                    desc += f" (part {k} of {len(pieces)} of a long file)"
                elif regrouped:
                    desc += "; items grouped by site and topic"
                desc += "."
                sib_prev = index_children[folder][-1][0] if index_children[folder] else None
                fields = {
                    "title": title, "description": desc, "info": INFO[category], "category": category,
                    "tags": tags_for(note, section, title, u.get("path", ""), category),
                    "concepts": concepts_of(piece, title0),
                    "date generated": today, "date": today,
                    "source-set": "batch-2" if (u.get("path") or "").startswith("llm-raw-") else "batch-1",
                    "sources": [u["src"] or ""], "aliases": sorted({u["title_raw"], title0} - {title}),
                    "related": [f"[[{note}]]"] + ([f"[[{sib_prev}]]"] if sib_prev else []), "word-count": pw}
                write_note(folder, slug, fields, body)
                index_children[folder].append((slug, title))
                hub_children[note][section].append((slug, title))
                all_tags.update(fields["tags"])
                log["written"].append((f"{folder}/{slug}.md", f"{LABELS[category]}, {pw:,} words" + (", regrouped" if regrouped else "") + (f", part {k}/{len(pieces)}" if len(pieces) > 1 else "")))
        except Exception as exc:  # one bad unit never stops the run
            log["errors"].append((f"{note}: {item.get('unit', {}).get('title_raw', 'short notes')}", f"{type(exc).__name__}: {exc}"))

    # ---- hubs, folder indexes, area indexes, root index
    area_hubs = collections.defaultdict(list)
    for slug, (fm, head, sections, tails) in parsed.items():
        area = notes[slug]["area"]
        title = fm_value(fm, "title").strip('"') or slug
        body = [f"# {title}", ""] + [l for l in head if l.strip() and not l.startswith("# ")]
        body += [""]
        for sec in sections:
            body += [f"## {sec['heading']}", ""] + [l for l in sec["intro"] if l.strip()]
            kids = hub_children[slug].get(sec["heading"], [])
            body += [""] + [f"- [[{s}|{t}]]" for s, t in kids] + [""]
        for tail in tails:
            body += [tail["heading"], ""] + [l for l in tail["lines"] if l.strip()] + [""]
        fields = {
            "title": title, "description": fm_value(fm, "description").strip('"'), "info": fm_value(fm, "info").strip('"'),
            "category": "hub", "tags": ([notes[slug]["short"], "hub", area] + [t for t in parse_list(fm_value(fm, "tags")) if t in base_vocab])[:8], "concepts": parse_list(fm_value(fm, "concepts"))[:8],
            "date generated": today, "date": today, "source-set": "batch-1+batch-2", "sources": [], "aliases": [],
            "related": [], "word-count": 0}
        fields["word-count"] = words("\n".join(body))
        write_note(area, slug, fields, "\n".join(body))
        used_slugs.add(slug)
        area_hubs[area].append((slug, title))
        all_tags.update(fields["tags"])
        log["written"].append((f"{area}/{slug}.md", "hub page"))
    folders_by_area = collections.defaultdict(list)
    for folder, kids in index_children.items():
        area, topic = folder.split("/")
        folders_by_area[area].append((topic, len(kids)))
        body = [f"# {topic.replace('-', ' ').capitalize()}", ""] + [f"- [[{s}|{t}]]" for s, t in kids]
        fields = {"title": topic.replace("-", " ").capitalize(), "description": f"Index of {len(kids)} notes in this folder.",
                  "info": "Use when you want to browse every note in this folder.", "category": "index",
                  "tags": ["index", area], "concepts": [], "date generated": today, "date": today, "source-set": "batch-1+batch-2",
                  "sources": [], "aliases": [], "related": [], "word-count": len(kids)}
        write_note(folder, "index", fields, "\n".join(body))
    for area, hubs in area_hubs.items():
        body = [f"# {area.replace('-', ' ').capitalize()}", "", "## Hub pages", ""] + [f"- [[{s}|{t}]]" for s, t in sorted(hubs)]
        body += ["", "## Folders", ""] + [f"- `{t}` ({n} notes)" for t, n in sorted(folders_by_area[area])]
        fields = {"title": area.replace("-", " ").capitalize(), "description": f"Index of the {area} area.",
                  "info": "Use when you want to browse this area.", "category": "index", "tags": ["index", area], "concepts": [],
                  "date generated": today, "date": today, "source-set": "batch-1+batch-2", "sources": [], "aliases": [], "related": [], "word-count": len(hubs)}
        write_note(area, "index", fields, "\n".join(body))
    root = [f"---\ntitle: \"Index\"\nupdated: {today}\ndraft: {'true' if args.draft else 'false'}\n---", "", "# Index", "", "Catalog of every area, hub page and folder. Updated on every ingest.", ""]
    for area in sorted(area_hubs):
        root += [f"## {area.replace('-', ' ').capitalize()}", ""] + [f"- [[{s}|{t}]]: {fm_value(parsed[s][0], 'description').strip(chr(34))}" for s, t in sorted(area_hubs[area])] + [""]
    (new_dir / "index.md").write_text("\n".join(root), encoding="utf-8")
    vocab_path = Path(args.vocab)
    vocab_path.parent.mkdir(parents=True, exist_ok=True)
    vocab_path.write_text("\n".join(f"{t}\t{all_tags.get(t, 0)}" for t in sorted(vocab)) + "\n", encoding="utf-8")
    log["notes_total"] = len(log["written"])


def write_results_log(path: Path, meta: dict, log: dict):
    w, e, wn, sk = log["written"], log["errors"], log["warnings"], log["skipped"]
    lines = [
        "restructure_wiki results log", f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Input       : {meta['old']} (old flat notes), map {meta['map']}",
        f"Output      : {meta['new']} (new folders), tag vocabulary {meta['vocab']}",
        f"Force mode  : {meta['force']}   Regroup lists: {meta['regroup']}", "",
        "SUMMARY", f"  Notes and pages written this run     : {len(w)}", f"  Skipped (already in output)          : {len(sk)}",
        f"  Skipped on purpose                   : {len(log['purpose'])}", f"  Errors                               : {len(e)}",
        f"  Warnings                             : {len(wn)}", "",
        f"SUCCESSFUL: WRITTEN ({len(w)})", *([f"  {p}\n    {d}" for p, d in w] or ["  (none)"]), "",
        f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(sk)})", *([f"  {p}" for p in sk] or ["  (none)"]), "",
        f"SKIPPED ON PURPOSE ({len(log['purpose'])})", *([f"  {p}\n    {d}" for p, d in log["purpose"]] or ["  (none)"]), "",
        f"ERRORS ({len(e)})", *([f"  {p}\n    {d}" for p, d in e] or ["  (none)"]), "",
        f"WARNINGS ({len(wn)})", *([f"  {p}\n    {d}" for p, d in wn] or ["  (none)"]), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Split the flat wiki into topic folders with full frontmatter.")
    ap.add_argument("--old", required=True, help="folder with the old flat notes")
    ap.add_argument("--new", default="wiki", help="output folder (default wiki)")
    ap.add_argument("--map", default="topics/restructure-map.toml")
    ap.add_argument("--vocab", default="data/tag-vocabulary.txt")
    ap.add_argument("--topics", default="topics", help="folder with the specs the old notes were compiled from")
    ap.add_argument("--assign", default="topics/batch2-assignments.tsv", help="assignments table used for the old notes")
    ap.add_argument("--threshold", type=int, default=15000, help="words; larger files are split, not regrouped")
    ap.add_argument("--tiny", type=int, default=300, help="words; files this small are collected into short-notes pages")
    ap.add_argument("--min-folder", type=int, default=3, help="topic folders with fewer pages than this are folded into a sibling folder")
    ap.add_argument("--no-regroup", dest="regroup", action="store_false")
    ap.add_argument("--published", dest="draft", action="store_false", help="write draft: false instead of the default draft: true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    started = datetime.now()
    log = {"written": [], "errors": [], "warnings": [], "skipped": [], "purpose": []}
    try:
        cfg = tomllib.loads(Path(args.map).read_text(encoding="utf-8"))
        first = next(iter(cfg["notes"].items()))
        hub = Path(args.new) / first[1]["area"] / f"{first[0]}.md"
        if hub.exists() and not args.force:
            log["skipped"] = [f"{hub} (hubs and folders already exist; use --force to redo)"]
        else:
            write_all(args, log)
    except Exception as exc:
        log["errors"].append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
            "duration": str(finished - started).split(".")[0], "old": args.old, "map": args.map, "new": args.new,
            "vocab": args.vocab, "force": args.force, "regroup": args.regroup}
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    write_results_log(log_path, meta, log)
    print(f"{len(log['written'])} pages written, {len(log['errors'])} errors, {len(log['warnings'])} warnings")
    print(f"Results log: {log_path.resolve()}")
    return 1 if log["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
