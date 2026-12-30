#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
stock_landing_pages.py - Vecteezy and Vexels image URLs -> the landing page of each image.

What it does:
- Reads image URLs from a text file (one per line, # comments ok).
- Builds the landing page from the id in the URL:
    vecteezy.com .../041/303/621/...   -> https://www.vecteezy.com/png/041303621/
    vecteezy.com .../user/avatar/ID/.. -> https://www.vecteezy.com/members/ID
    images.vexels.com .../3/ID/.../HASH-NAME.png
                                       -> https://www.vexels.com/png-svg/preview/ID/NAME
- Opens each landing page once and records the page it ends on, its title, and
  whether the page itself shows the same image (its id or file name).
- Skips URLs already in the output CSV unless --force is given.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/web/stock_landing_pages.py urls.txt                  # writes ./landing-pages.csv
    uv run scripts/web/stock_landing_pages.py urls.txt --output out.csv
    uv run scripts/web/stock_landing_pages.py urls.txt --force          # redo URLs already in the output
"""

import argparse
import csv
import html
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

USER_AGENT = "stock-landing-pages/1.0 (personal bookmark tooling)"
DELAY_SECONDS = 1.0
MAX_RETRIES = 3
COLUMNS = ["image_url", "landing_page", "final_url", "title", "site", "asset_id", "check"]

VECTEEZY = re.compile(r"^https?://(?:www|static)\.vecteezy\.com/.*?/(\d{3})/(\d{3})/(\d{3})/")
AVATAR = re.compile(r"^https?://static\.vecteezy\.com/system/user/avatar/(\d+)/([^/?]+)")
VEXELS = re.compile(r"^https?://images\.vexels\.com/media/users/\d+/(\d+)/.*/([0-9a-f]{32})(?:_\d+)?-([^/?]+)\.\w+")


def landing(url):
    """Return (site, id, landing page, text the page must contain), or None."""
    m = AVATAR.match(url)
    if m:
        return "Vecteezy member", m[1], f"https://www.vecteezy.com/members/{m[1]}", f"avatar/{m[1]}/"
    m = VECTEEZY.match(url)
    if m:
        return "Vecteezy", "".join(m.groups()), f"https://www.vecteezy.com/png/{''.join(m.groups())}/", "/".join(m.groups())
    m = VEXELS.match(url)
    if m:
        return "Vexels", m[1], f"https://www.vexels.com/png-svg/preview/{m[1]}/{m[3]}", m[2]
    return None


def fetch(url):
    for attempt in range(MAX_RETRIES):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=40) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status} (not a normal page)")
                return r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or attempt == MAX_RETRIES - 1:
                raise
            wait = e.headers.get("Retry-After", "")
            time.sleep(min(int(wait) if wait.isdigit() else 15 * (attempt + 1), 120))


def first(pattern, text):
    m = re.search(pattern, text, re.I | re.S)
    return " ".join(html.unescape(m[1]).split()) if m else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--output", default="landing-pages.csv")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    start = datetime.now()
    urls = [u.strip() for u in Path(args.input).read_text(encoding="utf-8").splitlines()]
    urls = [u for u in urls if u and not u.startswith("#")]
    out = Path(args.output)
    old = {}
    if out.exists() and not args.force:
        with out.open(encoding="utf-8", newline="") as f:
            old = {r["image_url"]: r for r in csv.DictReader(f)}

    done, already, skipped, errors, warnings, pages = [], [], [], [], [], {}
    new_file = args.force or not out.exists()
    with out.open("w" if new_file else "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        if new_file:
            w.writeheader()
        seen = set()
        for url in urls:
            if url in old or url in seen:
                already.append((url, "in output" if url in old else "repeated in input"))
                continue
            seen.add(url)
            info = landing(url)
            if not info:
                skipped.append((url, "no image id in the URL"))
                continue
            site, asset_id, page, needle = info
            try:
                if page not in pages:
                    pages[page] = fetch(page)
                    time.sleep(DELAY_SECONDS)
                final, body = pages[page]
                # og:image is the page's own picture; related images elsewhere do not count.
                own = " ".join(re.findall(r'<meta[^>]*og:image[^>]*>', body, re.I))
                if needle in own:
                    check = "page's main image matches"
                elif needle in body:
                    check = "image found on page"
                else:
                    check = "page opens, image not confirmed"
                    warnings.append((url, f"{check}: {final}"))
                title = first(r"<h1[^>]*>(.*?)</h1>", body) or first(r"<title[^>]*>(.*?)</title>", body)
                title = " ".join(re.sub(r"<[^>]+>", " ", title).split())
                w.writerow(dict(zip(COLUMNS, [url, page, final, title, site, asset_id, check])))
                f.flush()
                done.append((url, final))
            except Exception as e:  # one bad page never stops the run
                errors.append((url, f"{page}: {e}"))

    end = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
             f"Input       : {args.input}", f"Output      : {out}", "", "SUMMARY",
             f"  Total          : {len(urls)}", f"  Done this run  : {len(done)}",
             f"  Already done   : {len(already)}", f"  Skipped        : {len(skipped)}",
             f"  Errors         : {len(errors)}", f"  Warnings       : {len(warnings)}"]
    for name, items in [("SUCCESSFUL: WRITTEN", done), ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already),
                        ("SKIPPED ON PURPOSE: NO LANDING PAGE", skipped), ("ERRORS", errors), ("WARNINGS", warnings)]:
        lines += ["", f"{name} ({len(items)})"]
        lines += [f"{a}\n    {b}" for a, b in items] or ["(none)"]
    log.open("x", encoding="utf-8").write("\n".join(lines) + "\n")
    print(f"{len(done)} written, {len(already)} already done, {len(skipped)} skipped, {len(errors)} errors")
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
