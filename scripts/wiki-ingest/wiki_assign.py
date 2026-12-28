"""
wiki_assign.py - Shared helper for compile_notes.py and verify_notes.py (imported, not run).

What it does:
- Reads an assignments table: one rule per line, `pattern | slug | heading`
  (blank lines and lines starting with # are ignored). `pattern` is a shell-style
  pattern matched against the path relative to the raw folder (`*` also matches `/`).
  The FIRST matching rule wins. `slug` is the note the file goes into, or one of:
    EXCLUDE       left out of every note; `heading` is the reason
    EXCLUDE-TEXT  same, and the full text is copied into the exclusions file
    CSV           goes to the links master CSV instead of a note; `heading` is ignored
- Reads a duplicates CSV (from inventory.py). In every group the file to keep is the
  first path under `--keep-first` (default raw-input/, the files already in the wiki), else
  the alphabetically first path. Other members under the new folders are redundant copies.
- expand() returns which files go where, plus anything unassigned, so both scripts
  agree on exactly which files a run covers.
"""

import csv
import fnmatch
from collections import defaultdict
from pathlib import Path

TEXT_SUFFIXES = {".md", ".txt", ".html", ".csv", ".mdx", ".astro", ".yaml", ".yml", ".json", ".txt-info", ".toml", ".js", ".css"}
SKIP_NAMES = {".DS_Store", ".gitkeep"}
# HTML tags the Markdown converter drops; compile_notes.py keeps them in an appendix code block
RAW_TAGS = ["script", "style", "iframe", "link", "meta", "source", "embed", "object", "form", "input", "button", "svg"]


def load_rules(path: str):
    rules = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3:
            raise ValueError(f"{path} line {n}: expected 'pattern | slug | heading'")
        rules.append((parts[0], parts[1], "|".join(parts[2:]).strip()))
    return rules


def load_redundant(dup_csv: str, new_prefixes, keep_first: str = "raw-input/"):
    """Map each redundant new path to (kept path, kind, similarity)."""
    groups = defaultdict(list)
    kinds = {}
    for row in csv.DictReader(open(dup_csv, encoding="utf-8")):
        groups[row["group"]].append(row["path"])
        kinds[row["group"]] = (row["kind"], row["similarity"])
    out = {}
    for gid, paths in groups.items():
        old = sorted(p for p in paths if p.startswith(keep_first))
        keep = old[0] if old else sorted(paths)[0]
        for p in paths:
            if p != keep and p.startswith(tuple(new_prefixes)):
                out[p] = (keep, *kinds[gid])
    return out


def is_text(path: Path) -> bool:
    """True for files with a known text suffix, or no suffix and valid UTF-8."""
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return True
    if suffix == "":
        try:
            path.read_bytes().decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
    return False


def universe(raw: Path, prefixes):
    files = []
    for prefix in prefixes:
        for p in sorted((raw / prefix).rglob("*")):
            if p.is_file() and p.name not in SKIP_NAMES and not p.name.startswith("._") and "__MACOSX" not in p.parts:
                files.append(p.relative_to(raw).as_posix())
    return files


def expand(raw: Path, rules, redundant: dict, prefixes):
    """Return dict: by_slug {slug: {heading: [paths]}}, redundant [(path, kept, kind, sim)],
    excluded [(path, reason, keep_text)], csv [paths], unassigned [paths], binary [paths]."""
    res = {"by_slug": defaultdict(lambda: defaultdict(list)), "redundant": [], "excluded": [],
           "csv": [], "unassigned": [], "binary": []}
    for path in universe(raw, prefixes):
        if not is_text(raw / path):
            res["binary"].append(path)
            continue
        if path in redundant:
            res["redundant"].append((path, *redundant[path]))
            continue
        for pattern, slug, heading in rules:
            if fnmatch.fnmatchcase(path, pattern):
                if slug == "CSV":
                    res["csv"].append(path)
                elif slug in ("EXCLUDE", "EXCLUDE-TEXT"):
                    res["excluded"].append((path, heading, slug == "EXCLUDE-TEXT"))
                else:
                    res["by_slug"][slug][heading].append(path)
                break
        else:
            res["unassigned"].append(path)
    return res
