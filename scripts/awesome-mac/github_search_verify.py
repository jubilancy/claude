#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
github_search_verify.py - run GitHub repo searches and keep only live, non-archived repos.

What it does:
- Reads queries from a text file, one per line: `category | github search query`
  (blank lines and # comments are ignored). Example:
      menu-bar | topic:menubar-app language:swift stars:>300
- Runs each query through `gh api search/repositories` (the only GitHub read
  path that works in this environment), asks for non-archived repos only, and
  records name, URL, stars, last push date, archived flag and the repo's own
  GitHub description (so descriptions come from the live page, not memory).
- Drops repos already seen under an earlier query in the same run.
- Sleeps between queries and backs off on rate limits; one failed query never
  stops the run.
- Writes a CSV of the results (stars-sorted per category) so a curated list
  can be built from verified data.
- Writes results-log-{timestamp}.txt in the current folder every run, with a
  SUMMARY block and one list per outcome (written, skipped, errors, warnings).

Usage:
    uv run scripts/awesome-mac/github_search_verify.py queries.txt
    uv run scripts/awesome-mac/github_search_verify.py queries.txt --output repos.csv --per-page 15
    uv run scripts/awesome-mac/github_search_verify.py queries.txt --delay 8
"""

import argparse
import csv
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

COLUMNS = ["category", "full_name", "url", "stars", "pushed_at", "archived", "description", "query"]


def gh_search(query: str, per_page: int) -> list:
    """Run one repo search; retry with backoff when rate limited."""
    wait = 20.0
    for attempt in range(5):
        proc = subprocess.run(
            ["gh", "api", "-X", "GET", "search/repositories", "-f", f"q={query} archived:false",
             "-f", f"per_page={per_page}", "-f", "sort=stars"],
            capture_output=True, text=True)
        if proc.returncode == 0:
            return json.loads(proc.stdout).get("items", [])
        err = (proc.stderr + proc.stdout).lower()
        if "rate limit" in err or "403" in err or "429" in err:
            time.sleep(wait)
            wait *= 2
            continue
        raise RuntimeError((proc.stderr or proc.stdout).strip()[:300])
    raise RuntimeError("rate limited after 5 retries")


def write_results_log(path: Path, meta: dict, written, skipped_dupe, skipped_archived, errors, warnings) -> None:
    def block(title, items):
        lines = [f"{title} ({len(items)})"]
        if not items:
            lines.append("  (none)")
        for item, detail in items:
            lines.append(f"  {item}")
            if detail:
                lines.append(f"      {detail}")
        return "\n".join(lines)

    total = len(written) + len(skipped_dupe) + len(skipped_archived)
    out = [
        "RESULTS LOG",
        f"Run started : {meta['start']:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {meta['end']:%Y-%m-%d %H:%M:%S} (duration {meta['end'] - meta['start']})",
        f"Input       : {meta['input']}",
        f"Output      : {meta['output']}",
        "",
        "SUMMARY",
        f"  Total repos seen          : {total}",
        f"  Written this run          : {len(written)}",
        f"  Already done (skipped)    : {len(skipped_dupe)}",
        f"  Skipped on purpose        : {len(skipped_archived)}",
        f"  Errors                    : {len(errors)}",
        "",
        block("SUCCESSFUL: WRITTEN", written), "",
        block("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", skipped_dupe), "",
        block("SKIPPED ON PURPOSE: ARCHIVED", skipped_archived), "",
        block("ERRORS", errors), "",
        block("WARNINGS", warnings), "",
    ]
    path.write_text("\n".join(out), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("queries", type=Path, help="text file: `category | query` per line")
    ap.add_argument("--output", type=Path, default=Path("repos.csv"))
    ap.add_argument("--per-page", type=int, default=10)
    ap.add_argument("--delay", type=float, default=7.0, help="seconds between queries")
    args = ap.parse_args()

    start = datetime.now()
    log_path = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    written, skipped_dupe, skipped_archived, errors, warnings = [], [], [], [], []
    seen = set()

    try:
        lines = args.queries.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        print(f"Cannot read {args.queries}: {exc}", file=sys.stderr)
        return 1

    with args.output.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or "|" not in line:
                continue
            category, query = (part.strip() for part in line.split("|", 1))
            try:
                items = gh_search(query, args.per_page)
            except Exception as exc:  # one bad query never stops the run
                errors.append((f"{category} | {query}", str(exc)))
                continue
            if not items:
                warnings.append((f"{category} | {query}", "no results"))
            for it in items:
                name = it["full_name"]
                if it.get("archived"):
                    skipped_archived.append((name, "archived"))
                    continue
                if name in seen:
                    skipped_dupe.append((name, f"already listed; seen again under {category}"))
                    continue
                seen.add(name)
                writer.writerow({
                    "category": category, "full_name": name, "url": it["html_url"],
                    "stars": it["stargazers_count"], "pushed_at": it["pushed_at"][:10],
                    "archived": it["archived"], "description": (it.get("description") or "").replace("\n", " "),
                    "query": query})
                fh.flush()
                written.append((name, f"{it['stargazers_count']} stars, pushed {it['pushed_at'][:10]}: {category}"))
            time.sleep(args.delay)

    end = datetime.now()
    write_results_log(log_path, {"start": start, "end": end, "input": str(args.queries),
                                 "output": str(args.output)},
                      written, skipped_dupe, skipped_archived, errors, warnings)
    print(f"Wrote {len(written)} repos to {args.output}")
    print(f"Log: {log_path.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
