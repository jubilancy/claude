#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# ///
"""
loc_json.py - loc.gov links -> complete JSON, every page of results merged into one file per link.

What it does:
- Takes loc.gov collection, search, format (/photos/, /books/ ...) and item links,
  as arguments or from a text file (one per line, # comments ok).
- Also takes older www.loc.gov/pictures/ links (related, search, collection), which
  have exact subject and format headings and sometimes more items than the newer site.
- Asks for the JSON version of each link and pages through to the last result.
  Filters and search words already in the link (q, fa, dates, sb) are kept.
- Writes one <name>.json per link: the source link, title, description, the total
  loc.gov reports, how many were saved, and all results (exact repeats dropped by id).
- Stays under loc.gov's limit of 20 requests a minute (going over blocks for an hour).
- loc.gov sometimes cuts a large page off midway. Such a page is asked for again,
  then in halves, so no results are lost.
- Items can swap places between pages, so if any are missing after one pass it goes
  through again in another sort order until none are, up to three passes.
- An interrupted link carries on where it stopped. A finished link is skipped
  unless --force is given.
- loc.gov does not page past item 100,000. A larger link is saved up to there
  and listed under WARNINGS; narrow it with a filter to get the rest.
- Writes results-log-{timestamp}.txt in the current folder on every run.

Usage:
    uv run scripts/loc/loc_json.py "https://www.loc.gov/collections/cabinet-of-american-illustration/"
    uv run scripts/loc/loc_json.py --input urls.txt --out-dir loc
    uv run scripts/loc/loc_json.py --input urls.txt --count      # only report how many results each link has
    uv run scripts/loc/loc_json.py --input urls.txt --force      # fetch finished links again
"""

import argparse
import gzip
import hashlib
import html
import http.client
import json
import re
import signal
import sys
import time
import urllib.error
import urllib.parse as up
import urllib.request as ur
from datetime import datetime
from pathlib import Path

USER_AGENT = "loc-json/1.0 (personal collection tooling)"
SECONDS_BETWEEN_REQUESTS = 3.5  # about 17 a minute; the limit is 20
MAX_ITEMS = 100_000  # loc.gov does not page past this
PAGE_SIZE = 100  # bigger pages often arrive cut off; must halve cleanly
MIN_PAGE_SIZE = 25
BLOCK_WAITS = (60, 180)  # seconds to wait after a 429 or CAPTCHA before giving up
OLD_CATALOG = "https://www.loc.gov/pictures/"  # Prints & Photographs Online Catalog
DROP_PARAMS = {"fo", "c", "sp", "at", "at!", "st"}

_last_request = 0.0


class SkipLink(Exception):
    """A link that is skipped on purpose (not an error)."""


class Blocked(Exception):
    """loc.gov is refusing requests; the whole run should stop."""


class BadPage(Exception):
    """A page that could not be read in full."""


def fetch(url: str) -> dict:
    """GET one JSON document at a polite pace. Raises BadPage if it arrives broken."""
    global _last_request
    for wait in (*BLOCK_WAITS, None):
        time.sleep(max(0.0, _last_request + SECONDS_BETWEEN_REQUESTS - time.monotonic()))
        _last_request = time.monotonic()
        req = ur.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        try:
            with ur.urlopen(req, timeout=90) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                if e.code >= 500:
                    raise BadPage(f"HTTP {e.code}") from e
                raise
        except (OSError, EOFError, http.client.HTTPException) as e:
            raise BadPage(f"connection problem: {e!r}") from e
        else:
            if body.lstrip()[:1] != b"<":
                try:
                    data = json.loads(body)
                except ValueError as e:
                    raise BadPage("page was cut off") from e
                if not isinstance(data, dict):
                    raise BadPage("unexpected JSON")
                return data
            if b"captcha" not in body.lower():
                raise BadPage("got a web page instead of JSON")
        if wait is None:
            raise Blocked("loc.gov is refusing requests; run again in an hour to carry on")
        print(f"  loc.gov asked for a pause, waiting {wait}s")
        time.sleep(wait)
    raise AssertionError("unreachable")


def fetch_retry(url: str, tries: int) -> dict:
    for n in range(1, tries + 1):
        try:
            return fetch(url)
        except BadPage as e:
            print(f"  try {n}/{tries}: {e}")
            if n == tries:
                raise
            time.sleep(5 * n)
    raise AssertionError("unreachable")


def normalize(link: str) -> tuple[str, list[tuple[str, str]]]:
    """Return (base url, query params to keep) for a loc.gov link."""
    parts = up.urlsplit(link if "://" in link else "https://" + link)
    if (parts.hostname or "").lower() not in ("loc.gov", "www.loc.gov"):
        raise SkipLink("not a www.loc.gov link")
    path = re.sub(r"/{2,}", "/", parts.path + "/")
    item = re.match(r"/pictures/(?:.*/)?item/([^/]+)/", path)
    if item:
        path = f"/item/{item[1]}/"
    old = re.match(r"/pictures/(?:(related|search)/|collection/([^/]+)/)", path)
    if old and not item:  # Prints & Photographs Online Catalog, which has its own JSON
        params = [(k, v) for k, v in up.parse_qsl(parts.query) if k not in DROP_PARAMS]
        if old[2] and not any(k == "co" for k, _ in params):
            params.append(("co", old[2]))
        return f"https://www.loc.gov/pictures/{old[1] or 'search'}/", params
    if path.startswith("/pictures/"):
        raise SkipLink("a /pictures/ page without a list of results")
    coll = re.match(r"/collections/[^/]+/", path)
    if coll:
        path = coll[0]  # drops about-this-collection/ and similar tabs
    elif path == "/":
        raise SkipLink("the loc.gov home page has no results")
    params = [(k, v) for k, v in up.parse_qsl(parts.query) if k not in DROP_PARAMS]
    return f"https://www.loc.gov{path}", params


def build(base: str, params: list, **extra) -> str:
    return base + "?" + up.urlencode([*params, ("fo", "json"), *extra.items()], safe=",:!|")


def slug(base: str, params: list) -> str:
    text = up.urlsplit(base).path.strip("/") + " " + " ".join(v for _, v in params)
    name = re.sub(r"[^a-z0-9]+", "-", text.lower().removeprefix("collections/")).strip("-")
    if params or len(name) > 80:  # keep different filters apart
        name = f"{name[:80].strip('-')}-{hashlib.sha1(build(base, params).encode()).hexdigest()[:6]}"
    return name


def fetch_span(base: str, params: list, offset: int, size: int) -> dict:
    """Results offset..offset+size. A page that keeps breaking is fetched in halves."""
    old = base.startswith(OLD_CATALOG)
    extra = {} if old else {"at": "results,pagination"}
    url = build(base, params, **extra, c=size, sp=offset // size + 1)
    try:
        d = fetch_retry(url, 2 if size > MIN_PAGE_SIZE else 4)
        if old:
            d = {"results": d.get("results") or [], "pagination": {"of": d["search"]["hits"]}}
        return d
    except BadPage:
        if size <= MIN_PAGE_SIZE:
            raise
        half = size // 2
        print(f"  asking for {half} at a time")
        first = fetch_span(base, params, offset, half)
        if offset + half >= first["pagination"]["of"]:
            return first
        second = fetch_span(base, params, offset + half, half)
        return {"results": first["results"] + second["results"], "pagination": first["pagination"]}


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def describe(base: str, params: list) -> dict:
    """Title and description of a collection, from its about page."""
    if not base.startswith("https://www.loc.gov/collections/"):
        return {}
    d = fetch_retry(build(base + "about-this-collection/", [], at="title,content"), 3)
    content = d.get("content") if isinstance(d.get("content"), dict) else {}
    text = re.sub(r"<[^>]+>", " ", content.get("markup") or content.get("meta_description") or "")
    return {"title": d.get("title"), "description": " ".join(html.unescape(text).split())}


def run_link(link: str, out_dir: Path, *, force: bool, count_only: bool) -> tuple[str, str, list[str]]:
    """Returns (outcome, detail, warnings); outcome is 'done' or 'already'."""
    base, params = normalize(link)
    out = out_dir / f"{slug(base, params)}.json"
    if out.exists() and not force and not count_only:
        return "already", str(out), []

    if re.match(r"https://www\.loc\.gov/(item|resource)/", base):
        if count_only:
            return "done", "a single item", []
        data = fetch_retry(build(base, params, **{"at!": "more_like_this,related_items"}), 4)
        write_json(out, {"source_link": link, "fetched": datetime.now().isoformat(timespec="seconds"), **data})
        return "done", f"single item -> {out}", []

    if count_only:
        d = fetch_span(base, params, 0, MIN_PAGE_SIZE)
        if not isinstance(d.get("pagination"), dict):
            raise SkipLink("this page has no list of results")
        return "done", f"{d['pagination']['of']:,} results", []

    part = out_dir / f"{slug(base, params)}.partial.jsonl"
    if force:
        part.unlink(missing_ok=True)
    unique: dict[str, dict] = {}
    total, done_to, warnings = 0, {}, []  # done_to: sort order -> offset reached (-1 = finished)

    def add(page: dict) -> None:
        nonlocal total
        total = max(total, page["total"])  # loc.gov's count can change slightly between pages
        done_to[page["sort"]] = page["next_offset"]
        for r in page["results"]:
            unique.setdefault(r.get("id") or r.get("pk") or json.dumps(r, sort_keys=True), r)

    def save(page: dict) -> None:
        add(page)
        with part.open("a", encoding="utf-8") as f:
            f.write(json.dumps(page) + "\n")

    if part.exists():
        good = []
        for line in part.read_text(encoding="utf-8").splitlines():
            try:
                add(json.loads(line))
            except ValueError:
                break  # last line was cut off when the run was interrupted
            good.append(line)
        part.write_text("".join(x + "\n" for x in good), encoding="utf-8")
        print(f"  carrying on with {len(unique):,} already saved")

    # Items with equal sort values can swap places between pages, so one pass may
    # miss a few. Passes in other orders fill the gaps, and stop once nothing is missing.
    own = dict(params).get("sb")
    rest = [(k, v) for k, v in params if k != "sb"]
    # The older catalog is read in its own order first ("" = no sort given).
    first = own or ("" if base.startswith(OLD_CATALOG) else "title_s")
    for sort in dict.fromkeys([first, "date", "title_s_desc"]):
        if done_to and len(unique) >= min(total, MAX_ITEMS):
            break
        offset = done_to.get(sort, 0)
        if offset < 0:
            continue
        if done_to and sort not in done_to:
            print(f"  {total - len(unique):,} missing, checking again sorted by {sort}")
        latest = total
        while offset == 0 or offset < min(total, MAX_ITEMS):
            try:
                d = fetch_span(base, [*rest, ("sb", sort)] if sort else rest, offset, PAGE_SIZE)
            except urllib.error.HTTPError:
                if offset and offset >= latest:
                    break  # past the end by loc.gov's latest count
                raise
            if not isinstance(d.get("pagination"), dict):
                raise SkipLink("this page has no list of results")
            latest = d["pagination"]["of"]
            if not d["results"]:
                if offset >= latest:
                    break
                raise BadPage(f"empty page at {offset:,} of {latest:,}")
            offset += PAGE_SIZE
            save({"sort": sort, "next_offset": offset, "total": latest, "results": d["results"]})
            print(f"  {min(offset, total):,} of {total:,}")
            if len(done_to) > 1 and len(unique) >= total:
                break  # the gaps are filled
        save({"sort": sort, "next_offset": -1, "total": latest, "results": []})
        if total > MAX_ITEMS:
            break

    if total > MAX_ITEMS:
        warnings.append(f"has {total:,} results; loc.gov stops at {MAX_ITEMS:,}. Narrow it with a filter for the rest")
    elif len(unique) < total:
        warnings.append(f"loc.gov reports {total:,} results but only {len(unique):,} different ones came back")
    try:
        about = describe(base, params)
    except (BadPage, urllib.error.HTTPError) as e:
        about = {}
        warnings.append(f"no description saved: {e}")
    write_json(out, {"source_link": link, "fetched": datetime.now().isoformat(timespec="seconds"), **about,
                     "total_reported": total, "total_saved": len(unique), "results": list(unique.values())})
    part.unlink(missing_ok=True)
    return "done", f"{len(unique):,} results -> {out}", warnings


def write_log(started: datetime, source: str, out_dir: Path, lists: dict) -> Path:
    finished = datetime.now()
    total = sum(len(v) for k, v in lists.items() if k != "WARNINGS")
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.0f}s)",
             f"Input       : {source}", f"Output      : {out_dir}", "", "SUMMARY", f"  Total links: {total}"]
    lines += [f"  {k}: {len(v)}" for k, v in lists.items()]
    for k, v in lists.items():
        lines += ["", f"{k} ({len(v)})"]
        lines += [x for link, detail in v for x in (f"  {link}", f"      {detail}")] or ["  (none)"]
    path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    n = 2
    while path.exists():
        path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}-{n}.txt")
        n += 1
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description="loc.gov links -> complete JSON, all pages merged")
    ap.add_argument("links", nargs="*", help="loc.gov links")
    ap.add_argument("--input", type=Path, help="text file with one link per line")
    ap.add_argument("--out-dir", type=Path, default=Path("loc-json"))
    ap.add_argument("--count", action="store_true", help="only report how many results each link has")
    ap.add_argument("--force", action="store_true", help="fetch finished links again")
    a = ap.parse_args()
    links = list(a.links)
    if a.input:
        lines = (x.strip() for x in a.input.read_text(encoding="utf-8").splitlines())
        links += [x for x in lines if x and not x.startswith("#")]
    links = list(dict.fromkeys(links))
    if not links:
        ap.error("give at least one link, or --input")
    a.out_dir.mkdir(parents=True, exist_ok=True)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the log is written when stopped
    started = datetime.now()
    done, already, skipped, errors, warnings = [], [], [], [], []
    blocked = None
    try:
        for i, link in enumerate(links, 1):
            print(f"[{i}/{len(links)}] {link}")
            if blocked:
                errors.append((link, f"not tried: {blocked}"))
                continue
            try:
                outcome, detail, warns = run_link(link, a.out_dir, force=a.force, count_only=a.count)
                (done if outcome == "done" else already).append((link, detail))
                warnings += [(link, w) for w in warns]
                print(f"  {detail}")
            except SkipLink as e:
                skipped.append((link, str(e)))
                print(f"  skipped: {e}")
            except Blocked as e:
                blocked = str(e)
                errors.append((link, blocked))
            except Exception as e:  # one bad link never stops the run
                errors.append((link, f"{type(e).__name__}: {e}"))
                print(f"  error: {e}")
    except (KeyboardInterrupt, SystemExit):
        seen = {x for lst in (done, already, skipped, errors) for x, _ in lst}
        errors += [(x, "stopped before it finished; run again to carry on") for x in links if x not in seen]
        raise
    finally:
        log = write_log(started, str(a.input or "command line"), a.out_dir, {
            "SUCCESSFUL: COUNTED" if a.count else "SUCCESSFUL: WRITTEN": done,
            "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT": already,
            "SKIPPED ON PURPOSE: NOT A USABLE LOC.GOV LINK": skipped,
            "ERRORS": errors, "WARNINGS": warnings})
        print(f"Log: {log}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
