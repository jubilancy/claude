#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
inventory.py - Inventory a folder of notes and find exact and near duplicates.

What it does:
- Walks the input folder (default ./raw) and records, for every file: source set
  (first folder name; loose top-level files are "loose"; everything under
  quartz/ is one set), type, bytes, lines, words, SHA-256, heading count,
  code-fence count, URL count, and whether it has YAML frontmatter.
- Finds duplicate groups: exact (same bytes), normalized (same text after
  collapsing whitespace and case) and near (5-word shingle similarity at or
  above --threshold, default 0.85). Nothing is deleted or changed; the input
  folder is only read.
- Skips files already in the output inventory with an unchanged SHA-256
  BEFORE re-reading them (use --force to redo).
- Skips macOS junk (.DS_Store, ._* files, __MACOSX) and .gitkeep on purpose.
- Writes inventory.csv and duplicates.csv into --output (default ./inventory).
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped and errors, plus warnings. The log is
  written even if every file fails; one bad file never stops the run.

Usage:
    uv run scripts/wiki-ingest/inventory.py                      # ./raw -> ./inventory
    uv run scripts/wiki-ingest/inventory.py --input raw --output inventory
    uv run scripts/wiki-ingest/inventory.py --threshold 0.9      # stricter near-duplicates
    uv run scripts/wiki-ingest/inventory.py --force              # redo files already inventoried
"""

import argparse
import csv
import hashlib
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

COLUMNS = ["path", "set", "type", "bytes", "lines", "words", "sha256", "headings",
           "code_fences", "urls", "frontmatter", "text"]
SKIP_NAMES = {".DS_Store", ".gitkeep"}
TEXT_TYPES = {".md", ".txt", ".html", ".csv", ".yaml", ".yml", ".mdx", ".astro", ".json"}
URL_RE = re.compile(r"https?://[^\s)>\]\"']+")


class SkipFile(Exception):
    """Raised for files skipped on purpose (not errors)."""


def source_set(rel: Path) -> str:
    return rel.parts[0] if len(rel.parts) > 1 else "loose"


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def shingles(text: str, n: int = 5) -> set:
    words = norm(text).split()
    if len(words) < n:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def inspect(path: Path, rel: Path) -> dict:
    raw = path.read_bytes()
    row = {"path": str(rel), "set": source_set(rel), "type": path.suffix.lower() or "(none)",
           "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "text": 0}
    if row["type"] not in TEXT_TYPES:
        row.update(lines="", words="", headings="", code_fences="", urls="", frontmatter="", text=0)
        return row
    text = raw.decode("utf-8")  # raises UnicodeDecodeError -> logged as an error
    row.update(
        lines=text.count("\n") + (1 if text and not text.endswith("\n") else 0),
        words=len(text.split()),
        headings=len(re.findall(r"^#{1,6}\s", text, re.M)),
        code_fences=len(re.findall(r"^\s*```", text, re.M)) // 2,
        urls=len(URL_RE.findall(text)),
        frontmatter=int(text.startswith("---\n")),
        text=1,
    )
    return row


def load_existing(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {r["path"]: r for r in csv.DictReader(f)}


def find_duplicates(root: Path, rows: list, threshold: float):
    """Return list of (kind, similarity, [paths]) groups."""
    groups, text_rows = [], [r for r in rows if str(r.get("text")) == "1"]

    by_hash = defaultdict(list)
    for r in rows:
        by_hash[r["sha256"]].append(r["path"])
    exact = [v for v in by_hash.values() if len(v) > 1]
    in_exact = {p for g in exact for p in g}
    groups += [("exact", "1.00", sorted(g)) for g in exact]

    texts, by_norm = {}, defaultdict(list)
    for r in text_rows:
        try:
            texts[r["path"]] = (root / r["path"]).read_text(encoding="utf-8")
        except Exception:
            continue
        by_norm[hashlib.sha256(norm(texts[r["path"]]).encode()).hexdigest()].append(r["path"])
    for g in by_norm.values():
        if len(g) > 1 and not set(g) <= in_exact:
            groups.append(("normalized", "1.00", sorted(g)))

    in_group = {p for _, _, g in groups for p in g}
    sh = {p: shingles(t) for p, t in texts.items() if p not in in_group and len(t.split()) >= 20}
    paths = sorted(sh)
    for i, a in enumerate(paths):
        for b in paths[i + 1:]:
            sa, sb = sh[a], sh[b]
            if min(len(sa), len(sb)) / max(len(sa), len(sb)) < threshold:
                continue
            sim = len(sa & sb) / len(sa | sb)
            if sim >= threshold:
                groups.append(("near", f"{sim:.2f}", [a, b]))
    return groups


def write_results_log(log_path: Path, meta: dict, written, skipped_done, skipped_purpose, errors, warnings, groups) -> None:
    kinds = {k: sum(1 for g in groups if g[0] == k) for k in ("exact", "normalized", "near")}
    lines = [
        "inventory results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Input folder: {meta['input']}",
        f"Output dir  : {meta['output']}",
        f"Threshold   : {meta['threshold']}",
        f"Force mode  : {meta['force']}",
        "",
        "SUMMARY",
        f"  Files found                          : {meta['total']}",
        f"  Inventoried this run                 : {len(written)}",
        f"  Skipped (already in output)          : {len(skipped_done)}",
        f"  Skipped on purpose                   : {len(skipped_purpose)}",
        f"  Errors                               : {len(errors)}",
        f"  Warnings                             : {len(warnings)}",
        f"  Duplicate groups (exact/norm/near)   : {kinds['exact']}/{kinds['normalized']}/{kinds['near']}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {p}\n    {d}" for p, d in written] or ["  (none)"]
    lines += ["", f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_done)})"]
    lines += [f"  {p}" for p in skipped_done] or ["  (none)"]
    lines += ["", f"SKIPPED ON PURPOSE: MACOS JUNK AND PLACEHOLDERS ({len(skipped_purpose)})"]
    lines += [f"  {p}\n    {why}" for p, why in skipped_purpose] or ["  (none)"]
    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {p}\n    {e}" for p, e in errors] or ["  (none)"]
    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {p}\n    {w}" for p, w in warnings] or ["  (none)"]
    lines += ["", f"DUPLICATE GROUPS ({len(groups)})"]
    for kind, sim, g in groups:
        lines.append(f"  [{kind} {sim}]")
        lines += [f"    {p}" for p in g]
    if not groups:
        lines.append("  (none)")
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Inventory notes and find duplicates.")
    ap.add_argument("--input", default="raw", help="folder to inventory (default ./raw)")
    ap.add_argument("--output", default="inventory", help="folder for the CSVs (default ./inventory)")
    ap.add_argument("--threshold", type=float, default=0.85, help="near-duplicate similarity (default 0.85)")
    ap.add_argument("--force", action="store_true", help="redo files already in the inventory")
    args = ap.parse_args()

    started = datetime.now()
    root, out = Path(args.input), Path(args.output)
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    written, skipped_done, skipped_purpose, errors, warnings = [], [], [], [], []
    rows, groups, total = {}, [], 0

    try:
        out.mkdir(parents=True, exist_ok=True)
        inv_path = out / "inventory.csv"
        existing = {} if args.force else load_existing(inv_path)

        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = path.relative_to(root)
            total += 1
            try:
                if path.name in SKIP_NAMES or path.name.startswith("._") or "__MACOSX" in rel.parts:
                    raise SkipFile("macOS junk or placeholder")
                old = existing.get(str(rel))
                if old and old["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest():
                    rows[str(rel)] = old
                    skipped_done.append(str(rel))
                    continue
                row = inspect(path, rel)
                rows[str(rel)] = row
                written.append((str(rel), f"{row['set']} | {row['type']} | {row['bytes']} bytes"))
                if row["type"] not in TEXT_TYPES:
                    warnings.append((str(rel), "not a text type; recorded without text stats"))
                elif row["bytes"] == 0:
                    warnings.append((str(rel), "empty file"))
            except SkipFile as why:
                skipped_purpose.append((str(rel), str(why)))
            except Exception as exc:  # one bad file never stops the run
                errors.append((str(rel), f"{type(exc).__name__}: {exc}"))

        with inv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows[k] for k in sorted(rows))

        groups = find_duplicates(root, list(rows.values()), args.threshold)
        with (out / "duplicates.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["group", "kind", "similarity", "path"])
            for n, (kind, sim, g) in enumerate(groups, 1):
                for p in g:
                    w.writerow([n, kind, sim, p])
    except Exception as exc:
        errors.append(("(run)", f"{type(exc).__name__}: {exc}"))
    finally:
        finished = datetime.now()
        meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
                "duration": str(finished - started).split(".")[0], "input": str(root), "output": str(out),
                "threshold": args.threshold, "force": args.force, "total": total}
        write_results_log(log_path, meta, written, skipped_done, skipped_purpose, errors, warnings, groups)
        print(f"Inventoried {len(written)}, skipped {len(skipped_done)} done + {len(skipped_purpose)} on purpose, "
              f"{len(errors)} errors, {len(groups)} duplicate groups")
        print(f"Results log: {log_path.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
