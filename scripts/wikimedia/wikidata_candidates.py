#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["requests"]
# ///
"""
wikidata_candidates.py - terms -> top Wikidata candidates (Q-id, label, description).

What it does:
- Reads terms from a text file (one per line, # comments ok).
- Searches Wikidata (wbsearchentities, English) for each term and keeps the
  top N candidates with their Q-id, label and description.
- Skips terms already in the output CSV BEFORE any request (use --force to redo).
- Retries on 429/503, honoring Retry-After when present, with backoff.
- Writes each term as it goes, so an interrupted run keeps its results.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/wikimedia/wikidata_candidates.py terms.txt
    uv run scripts/wikimedia/wikidata_candidates.py terms.txt --output cands.csv --top 5 --force
"""

import argparse
import csv
import time
from datetime import datetime
from pathlib import Path

import requests

API = "https://www.wikidata.org/w/api.php"
UA = {"User-Agent": "wikidata-candidates/1.0 (personal bookmark tooling)"}
DELAY = 1.0
MAX_RETRIES = 6
COLUMNS = ["term", "rank", "qid", "label", "description"]


def search(sess, term, top):
    wait = 5.0
    for attempt in range(MAX_RETRIES + 1):
        r = sess.get(API, params={"action": "wbsearchentities", "search": term, "language": "en",
                                  "uselang": "en", "limit": top, "format": "json"}, timeout=30)
        if r.status_code in (429, 503) and attempt < MAX_RETRIES:
            time.sleep(min(float(r.headers.get("Retry-After", wait)), 120))
            wait *= 2
            continue
        r.raise_for_status()
        return r.json().get("search", [])
    return []


def section(title, items):
    lines = ["", f"{title} ({len(items)})"]
    lines += ["  (none)"] if not items else [x for i, d in items for x in (f"  {i}", f"      {d}")]
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--output", default="wikidata-candidates.csv")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    started = datetime.now()
    out = Path(a.output)
    rows = []
    if out.exists() and not a.force:
        with out.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    have = {r["term"] for r in rows}
    terms = list(dict.fromkeys(t.strip() for t in Path(a.input).read_text(encoding="utf-8").splitlines()
                               if t.strip() and not t.startswith("#")))
    sess = requests.Session()
    sess.headers.update(UA)
    written, already, errors, warnings = [], [], [], []

    def save():
        with out.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(rows)

    for term in terms:
        if term in have:
            already.append((term, "already in output"))
            continue
        try:
            hits = search(sess, term, a.top)
            for i, h in enumerate(hits, 1):
                rows.append({"term": term, "rank": i, "qid": h["id"], "label": h.get("label", ""),
                             "description": h.get("description", "")})
            if hits:
                written.append((term, f"{len(hits)} candidates, top: {hits[0]['id']} {hits[0].get('label', '')}"))
            else:
                warnings.append((term, "no candidates found"))
                rows.append({"term": term, "rank": 0, "qid": "Not found", "label": "", "description": ""})
            save()
        except Exception as e:  # one failure never stops the run
            errors.append((term, f"{type(e).__name__}: {e}"[:200]))
        time.sleep(DELAY)
    save()

    finished = datetime.now()
    log = f"results-log-{started:%Y-%m-%d_%H%M%S}.txt"
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} (duration {finished - started})",
             f"Input : {a.input}", f"Output: {out}", "", "SUMMARY",
             f"  total                 : {len(terms)}", f"  done this run         : {len(written)}",
             f"  already done (skipped): {len(already)}", "  skipped on purpose    : 0",
             f"  errors                : {len(errors)}"]
    lines += section("SUCCESSFUL: WRITTEN", written)
    lines += section("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already)
    lines += section("SKIPPED ON PURPOSE: none", [])
    lines += section("ERRORS", errors)
    lines += section("WARNINGS", warnings)
    Path(log).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out}. Results log: {log}")


if __name__ == "__main__":
    main()
