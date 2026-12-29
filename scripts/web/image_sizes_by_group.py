#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
image_sizes_by_group.py - Estimate the download size of picture links, per group, from a sample.

What it does:
- Reads a CSV with a column of picture links and, optionally, a group column
  (a sheet tab, an album, a folder name). Repeated links in a group count once.
- Splits each group by website and measures a random sample from each site. It
  asks for the file size only, and reads the file when the site gives none.
- Multiplies the average by the number of links and adds it up per group.
  Broken links (404, 410) count as 0 bytes, so the total is what would arrive.
- Stops asking a site after 6 refusals in a row (403, 429, 503, no answer) and
  reports that site as not fully measured. It never tries to get around a block.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/web/image_sizes_by_group.py links.csv --column image_url --group tab
    uv run scripts/web/image_sizes_by_group.py links.csv --sample 100 --delay 1
"""

import argparse
import collections
import csv
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

REFUSED = {403, 429, 503}
MAX_READ = 60_000_000


def ask(url, method):
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "image-size-check/1.0"})
    return urllib.request.urlopen(req, timeout=40)


def measure(url):
    """Return (bytes, "") or (None, reason). Dead links return (0, reason)."""
    for method in ("HEAD", "GET"):
        try:
            with ask(url, method) as r:
                kind = r.headers.get("content-type", "")
                length = int(r.headers.get("content-length") or 0)
                if kind.startswith("text/html"):
                    if method == "HEAD":
                        continue
                    return None, "web page, not a picture"
                if length and not r.headers.get("content-encoding"):
                    return length, ""
                if method == "GET":
                    n = 0
                    while n < MAX_READ and (block := r.read(1 << 16)):
                        n += len(block)
                    return n, ""
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return 0, f"HTTP {e.code}"
            if e.code == 429 or method == "GET":
                return None, f"HTTP {e.code}"
        except Exception as e:
            if method == "GET":
                return None, f"no answer: {e}"
    return None, "no size given"


def section(title, items):
    lines = ["", f"{title} ({len(items)})"]
    for name, detail in items:
        lines += [f"  {name}", f"      {detail}"]
    return lines if items else lines + ["  (none)"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--column", default="image_url")
    ap.add_argument("--group", default="")
    ap.add_argument("--sample", type=int, default=60, help="links to measure per group and site")
    ap.add_argument("--delay", type=float, default=0.5, help="seconds between requests to one site")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    started, rng = datetime.now(), random.Random(a.seed)

    strata, no_link, total = collections.defaultdict(dict), [], 0
    csv.field_size_limit(10**9)
    with open(a.input, newline="", encoding="utf-8-sig") as f:
        rows = csv.DictReader(f)
        missing = [c for c in (a.column, a.group) if c and c not in (rows.fieldnames or [])]
        if missing:
            sys.exit(f"No column named {', '.join(missing)}. Columns: {rows.fieldnames}")
        for i, r in enumerate(rows, 2):
            total += 1
            url, group = (r[a.column] or "").strip(), (r[a.group] if a.group else "") or "all"
            if url.startswith("http"):
                strata[group, urllib.parse.urlparse(url).netloc][url] = 1
            else:
                no_link.append((f"row {i} ({group})", "no picture link"))

    jobs = collections.defaultdict(list)
    for key, urls in strata.items():
        jobs[key[1]] += [(key, u) for u in rng.sample(list(urls), min(a.sample, len(urls)))]
    sizes, done, errors, stopped = collections.defaultdict(list), [], [], []
    lock = threading.Lock()

    def site(host):
        refused = 0
        for n, (key, url) in enumerate(jobs[host]):
            size, why = measure(url)
            with lock:
                if size is None:
                    errors.append((url, why))
                else:
                    sizes[key].append(size)
                    (errors if why else done).append((url, why or f"{size:,} bytes"))
            blocked = why.startswith("no answer") or why in {f"HTTP {c}" for c in REFUSED}
            refused = refused + 1 if blocked else 0
            if refused == 6:
                with lock:
                    stopped.append((host, f"refused 6 times in a row; {len(jobs[host]) - n - 1} not tried"))
                return
            time.sleep(a.delay)

    with ThreadPoolExecutor(16) as ex:
        list(ex.map(site, jobs))

    groups = collections.defaultdict(lambda: [0, 0.0, 0.0, []])
    for key, urls in strata.items():
        g, got = groups[key[0]], sizes[key]
        g[0] += len(urls)
        if not got:
            g[3].append(f"{key[1]} ({len(urls)} links)")
            continue
        g[1] += len(urls) * statistics.mean(got)
        if 1 < len(got) < len(urls):
            g[2] += (len(urls) * statistics.stdev(got)) ** 2 / len(got)
    table = []
    for name, (n, size, var, gaps) in sorted(groups.items(), key=lambda x: -x[1][1]):
        text = f"{n:,} links, {size / 1e9:.2f} GB, give or take {2 * var ** 0.5 / 1e9:.2f} GB"
        table.append((name, text + (f"; NOT MEASURED: {', '.join(gaps)}" if gaps else "")))
        print(f"{name}: {table[-1][1]}")

    finished = datetime.now()
    lines = [
        "image_sizes_by_group results log",
        f"Run started : {started:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).seconds}s)",
        f"Input       : {a.input}",
        "Output      : this log",
        "",
        "SUMMARY",
        f"  Total rows              : {total}",
        f"  Different links         : {sum(map(len, strata.values()))}",
        f"  Measured this run       : {len(done)}",
        "  Already done (skipped)  : 0",
        f"  Skipped, no picture link: {len(no_link)}",
        f"  Errors                  : {len(errors)}",
    ]
    lines += section("ESTIMATED SIZE PER GROUP", table) + section("SUCCESSFUL: MEASURED", done)
    lines += section("SKIPPED ON PURPOSE: NO PICTURE LINK", no_link)
    lines += section("ERRORS", errors) + section("WARNINGS", stopped)
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    while log.exists():
        log = log.with_name(log.stem + "-2.txt")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Results log: {log}")


if __name__ == "__main__":
    main()
