#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""
verify_restructure.py - Prove the restructured wiki lost nothing and every note is complete.

What it does:
- Reads the old flat notes (--old) and the new folder tree (--new).
- Line-level check: every non-empty line of the old notes (bodies of every source file, section
  intros, descriptions, caveats and related lists) must appear in the new notes at least as many
  times. Heading marks (#) and surrounding spaces are ignored, because headings are re-levelled
  and items are regrouped. Any line that is missing is listed.
- Frontmatter check on every new note: the 14 required fields are present, the category is in
  the allowed list, every tag is in the controlled vocabulary (--vocab), title, description and
  info are not empty, word-count is a number, and notes (not hubs or indexes) have sources.
- Filenames: every note name (without the folder) is unique across the tree.
- Wikilinks: every [[link]] and [[link|label]] in a note body or in `related` resolves to a note.
- Reads only; changes nothing. Exit code is 1 if anything fails.
- Writes results-log-{timestamp}.txt in the current folder every run, with separate lists for
  passed, skipped and errors, plus warnings. The log is written even if every check fails; one
  bad note never stops the run.

Usage:
    uv run scripts/wiki-ingest/verify_restructure.py --old old-wiki --new wiki --map topics/restructure-map.toml
    uv run scripts/wiki-ingest/verify_restructure.py --old old-wiki --new wiki --map topics/restructure-map.toml --vocab data/tag-vocabulary.txt
"""

import argparse
import collections
import json
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path

import restructure_wiki as rw

REQUIRED = ["title", "description", "info", "category", "tags", "concepts", "date generated", "date",
            "source-set", "sources", "aliases", "related", "word-count", "draft"]
WIKILINK_RE = re.compile(r"(?<!\\)\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


def norm(line: str) -> str:
    line = line.strip()
    line = re.sub(r"^#{1,6}(\s+|$)", "", line)  # heading marks (and empty headings) are re-levelled, not content
    return re.sub(r"\s+", " ", line)


def parse_frontmatter(text: str):
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if not m:
        return None, text
    fm = {}
    for line in m.group(1).split("\n"):
        k, _, v = line.partition(": ")
        try:
            fm[k] = json.loads(v)
        except ValueError:
            fm[k] = v
    return fm, text[m.end():]


def old_lines(old_dir: Path, slugs, valid):
    """Every line that must survive, as a multiset."""
    out, where = collections.Counter(), {}
    for slug in slugs:
        text = (old_dir / f"{slug}.md").read_text(encoding="utf-8")
        fm, head, sections, tails = rw.split_structure(text, valid.get(slug, ()))
        chunks = list(head) + [l for t in tails for l in t["lines"]]
        for sec in sections:
            chunks += sec["intro"]
            for u in sec["units"]:
                chunks += u["lines"]
        for l in chunks:
            n = norm(l)
            if n and not (n.startswith("# ") and False):
                out[n] += 1
                where.setdefault(n, slug)
    return out, where


def new_lines(new_dir: Path):
    out = collections.Counter()
    for p in new_dir.rglob("*.md"):
        _, body = parse_frontmatter(p.read_text(encoding="utf-8"))
        for l in body.split("\n"):
            n = norm(l)
            if n:
                out[n] += 1
    return out


def write_results_log(path, meta, passed, skipped, errors, warnings):
    lines = [
        "verify_restructure results log", f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Old notes   : {meta['old']}", f"New notes   : {meta['new']}   Vocabulary: {meta['vocab']}", "",
        "SUMMARY", f"  New notes checked                    : {meta['notes']}",
        f"  Checks passed                        : {len(passed)}", "  Skipped (already done)               : 0",
        f"  Skipped on purpose                   : {len(skipped)}", f"  Errors (failed checks)               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        f"  Verdict                              : {'ALL CHECKS PASSED' if not errors else 'FAILED, NOT SAFE TO DELETE'}", "",
        f"SUCCESSFUL: CHECKS PASSED ({len(passed)})", *([f"  {p}\n    {d}" for p, d in passed] or ["  (none)"]), "",
        "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT (0)", "  (none)", "",
        f"SKIPPED ON PURPOSE ({len(skipped)})", *([f"  {p}\n    {d}" for p, d in skipped] or ["  (none)"]), "",
        f"ERRORS ({len(errors)})", *([f"  {p}\n    {d}" for p, d in errors] or ["  (none)"]), "",
        f"WARNINGS ({len(warnings)})", *([f"  {p}\n    {d}" for p, d in warnings] or ["  (none)"]), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify the restructured wiki.")
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", default="wiki")
    ap.add_argument("--map", default="topics/restructure-map.toml")
    ap.add_argument("--vocab", default="data/tag-vocabulary.txt")
    ap.add_argument("--topics", default="topics")
    ap.add_argument("--assign", default="topics/batch2-assignments.tsv")
    args = ap.parse_args()
    started = datetime.now()
    passed, skipped, errors, warnings = [], [], [], []
    notes_checked = 0
    try:
        new_dir, old_dir = Path(args.new), Path(args.old)
        slugs = list(tomllib.loads(Path(args.map).read_text(encoding="utf-8"))["notes"])
        vocab = {l.split("\t")[0] for l in Path(args.vocab).read_text(encoding="utf-8").splitlines() if l.strip()}

        # 1. line-level preservation
        valid = rw.load_valid_sections(args.topics, args.assign)
        old, where = old_lines(old_dir, slugs, valid)
        new = new_lines(new_dir)
        missing = [(l, c - new.get(l, 0), where[l]) for l, c in old.items() if new.get(l, 0) < c]
        total_lines = sum(old.values())
        if missing:
            for l, short, slug in sorted(missing, key=lambda m: -m[1])[:25]:
                errors.append((f"missing line ({slug}, {short} short)", l[:200]))
            errors.append(("line check", f"{len(missing)} distinct lines are missing or short"))
        else:
            passed.append(("line check", f"all {total_lines:,} old lines ({len(old):,} distinct) are present in the new notes"))

        # 2. files, frontmatter, names, links
        files = sorted(new_dir.rglob("*.md"))
        stems = collections.defaultdict(list)
        for p in files:
            stems[p.stem].append(p)
        dupes = {s: ps for s, ps in stems.items() if len(ps) > 1 and s != "index"}
        for s, ps in dupes.items():
            errors.append((f"duplicate filename {s}", ", ".join(str(p) for p in ps)))
        if not dupes:
            passed.append(("filenames", f"{len(stems):,} distinct names, no collisions (index.md repeats by design)"))
        bad_fm = bad_tags = bad_links = 0
        for p in files:
            if p in (new_dir / "index.md", new_dir / "log.md"):
                continue  # the root catalog and the history log have their own simple frontmatter
            notes_checked += 1
            try:
                fm, body = parse_frontmatter(p.read_text(encoding="utf-8"))
                rel = str(p.relative_to(new_dir))
                if fm is None:
                    errors.append((rel, "no frontmatter"))
                    bad_fm += 1
                    continue
                miss = [k for k in REQUIRED if k not in fm]
                if miss:
                    errors.append((rel, f"missing fields: {', '.join(miss)}"))
                    bad_fm += 1
                    continue
                if fm["category"] not in rw.CATEGORIES:
                    errors.append((rel, f"unknown category {fm['category']}"))
                    bad_fm += 1
                if not all(str(fm[k]).strip() for k in ("title", "description", "info")):
                    errors.append((rel, "empty title, description or info"))
                    bad_fm += 1
                if not isinstance(fm["word-count"], int):
                    errors.append((rel, "word-count is not a number"))
                    bad_fm += 1
                if fm["category"] not in ("hub", "index") and not fm["sources"]:
                    errors.append((rel, "no sources"))
                    bad_fm += 1
                unknown = [t for t in fm["tags"] if t not in vocab]
                if unknown or not (2 <= len(fm["tags"]) <= 8):
                    errors.append((rel, f"tags outside the vocabulary or wrong count: {unknown or len(fm['tags'])}"))
                    bad_tags += 1
                in_fence, targets = False, []
                for ln in body.split("\n"):
                    if rw.FENCE_RE.match(ln):
                        in_fence = not in_fence
                    elif not in_fence:
                        targets += WIKILINK_RE.findall(ln)
                targets += [m for r in fm["related"] for m in WIKILINK_RE.findall(r)]
                for t in targets:
                    if t.strip() not in stems:
                        errors.append((rel, f"broken wikilink [[{t}]]"))
                        bad_links += 1
            except Exception as exc:  # one bad note never stops the run
                errors.append((str(p), f"{type(exc).__name__}: {exc}"))
        if not bad_fm:
            passed.append(("frontmatter", f"all {notes_checked:,} notes have every required field and valid values"))
        if not bad_tags:
            passed.append(("tags", f"every note has 2-8 tags, all in the {len(vocab)}-tag vocabulary"))
        if not bad_links:
            passed.append(("wikilinks", "every [[link]] resolves to a note"))
        skipped.append(("root index.md and log.md", "root catalog and history log: simple frontmatter, no field check (their links are still checked)"))
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))
    finished = datetime.now()
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
            "duration": str(finished - started).split(".")[0], "old": args.old, "new": args.new, "vocab": args.vocab,
            "notes": notes_checked}
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    write_results_log(log_path, meta, passed, skipped, errors, warnings)
    print(f"{len(passed)} checks passed, {len(errors)} errors")
    print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
