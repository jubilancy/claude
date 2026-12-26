#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
thumb_to_file.py - Wikimedia thumbnail URLs -> File: page URL + original file URL.

What it does:
- Reads Wikimedia image URLs from urls.txt (one per line, # comments ok) or a CSV
  (column auto-detected, or pass --column), or from URLs given on the command line.
- Works out the original file name from the thumbnail URL
  (thumb.wikimedia.org or upload.wikimedia.org/.../thumb/h/hh/Name.jpg/40px-Name.jpg)
  and builds the File: description page URL plus the full-size original URL.
  Plain (non-thumb) upload URLs are accepted too. Commons files give a
  commons.wikimedia.org page; files local to a wiki (e.g. wikipedia/en) give
  that wiki's page.
- Asks the MediaWiki API (action=query&prop=imageinfo, 50 titles per request)
  to confirm the file exists, follow redirects, and add the real original URL,
  width, height and MIME type. Use --no-verify to skip all network calls.
- Existing File: page URLs (commons or any wiki) are accepted too and just verified/normalised.
- Skips URLs already in the output CSV before any network request (--force redoes them).
- Retries on 429/503, honoring Retry-After.
- Writes each row as it goes, so an interrupted run keeps its results.
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped, errors and warnings.

Usage:
    uv run scripts/wikimedia/thumb_to_file.py                      # reads ./urls.txt, writes ./thumb-to-file.csv
    uv run scripts/wikimedia/thumb_to_file.py "https://thumb.wikimedia.org/wikipedia/commons/thumb/d/df/Karl_der_Grosse_Koelner_Dom.jpg/40px-Karl_der_Grosse_Koelner_Dom.jpg"
    uv run scripts/wikimedia/thumb_to_file.py --input links.csv --column image --output out.csv
    uv run scripts/wikimedia/thumb_to_file.py --no-verify          # parse only, no API calls
    uv run scripts/wikimedia/thumb_to_file.py --force              # redo URLs already in the output
"""

import argparse
import csv
import io
import json
import sys
import time
import urllib.error
import urllib.parse as up
import urllib.request as ur
from datetime import datetime
from pathlib import Path

USER_AGENT = "thumb-to-file/1.0 (personal bookmark tooling)"
BATCH_SIZE = 50  # titles per API request (MediaWiki limit for normal users)
BATCH_DELAY_SECONDS = 1.0
MAX_RETRIES = 5
RETRY_BASE_SECONDS = 5.0
RETRY_MAX_WAIT_SECONDS = 120.0

UPLOAD_HOSTS = {"upload.wikimedia.org", "thumb.wikimedia.org"}
COLUMNS = ["input_url", "file_name", "file_page_url", "original_url", "verified",
           "width", "height", "mime", "note"]


class SkipUrl(Exception):
    """Raised for URLs that should be skipped on purpose (not errors)."""


# --------------------------------------------------------------------------
# HTTP helper with retry
# --------------------------------------------------------------------------

def get_json(url: str, *, timeout: int = 40):
    delay = RETRY_BASE_SECONDS
    for attempt in range(MAX_RETRIES + 1):
        try:
            req = ur.Request(url, headers={"User-Agent": USER_AGENT})
            with ur.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < MAX_RETRIES:
                ra = e.headers.get("Retry-After", "")
                wait = min(float(ra) if ra.isdigit() else delay, RETRY_MAX_WAIT_SECONDS)
                print(f"  HTTP {e.code}, waiting {wait:.0f}s (retry {attempt + 1}/{MAX_RETRIES})")
                time.sleep(wait)
                delay *= 2
                continue
            raise


# --------------------------------------------------------------------------
# URL parsing
# --------------------------------------------------------------------------

def parse_file_page_url(u) -> dict:
    """Accept an existing File: page URL (/wiki/File:X or index.php?title=File:X) and normalise it."""
    host = u.hostname or ""
    if not host.endswith((".wikimedia.org", ".wikipedia.org")):
        raise SkipUrl("not a Wikimedia upload/thumb or File: page URL")
    if u.path.startswith("/wiki/"):
        title = up.unquote(u.path[len("/wiki/"):])
    else:
        title = up.parse_qs(u.query).get("title", [""])[0]
    if ":" not in title or title.split(":", 1)[0].lower() not in ("file", "image"):
        raise SkipUrl("not a File: page URL")
    name = title.split(":", 1)[1].replace("_", " ")
    page = f"https://{host}/wiki/File:{up.quote(name.replace(' ', '_'), safe='_(),!~*\'.-')}"
    return {"file_name": name, "wiki_host": host, "file_page_url": page, "original_url": ""}


def parse_thumb_url(raw: str) -> dict:
    """Return {file_name, wiki_host, original_url, file_page_url} from an upload/thumb URL."""
    u = up.urlparse(raw.strip())
    if u.hostname not in UPLOAD_HOSTS:
        return parse_file_page_url(u)
    parts = [up.unquote(p) for p in u.path.split("/") if p]
    # parts: project, lang, [thumb], h, hh, Name[, NNNpx-Name]
    if len(parts) < 5:
        raise ValueError("path too short to be a Wikimedia file URL")
    project, lang, rest = parts[0], parts[1], parts[2:]
    is_thumb = rest[0] == "thumb"
    if is_thumb:
        rest = rest[1:]
    if len(rest) < (4 if is_thumb else 3):
        raise ValueError("path too short to be a Wikimedia file URL")
    h, hh, name = rest[0], rest[1], rest[2]
    if len(h) != 1 or len(hh) != 2 or not hh.startswith(h):
        raise ValueError("hash directories (x/xy) not found in path")

    if project == "wikipedia" and lang == "commons":
        wiki_host = "commons.wikimedia.org"
    elif project == "wikipedia":
        wiki_host = f"{lang}.wikipedia.org"
    elif project in ("wikibooks", "wikinews", "wikiquote", "wikisource", "wikiversity",
                     "wikivoyage", "wiktionary"):
        wiki_host = f"{lang}.{project}.org"
    else:
        wiki_host = f"{lang}.{project}.org" if lang != "commons" else "commons.wikimedia.org"

    path_name = up.quote(name, safe="")
    original = f"https://upload.wikimedia.org/{project}/{lang}/{h}/{hh}/{path_name}"
    page = f"https://{wiki_host}/wiki/File:{up.quote(name.replace(' ', '_'), safe='_(),!~*\'.-')}"
    return {"file_name": name.replace("_", " "), "wiki_host": wiki_host,
            "original_url": original, "file_page_url": page}


# --------------------------------------------------------------------------
# API verification
# --------------------------------------------------------------------------

def verify_batch(wiki_host: str, names: list) -> dict:
    """Return {input file name -> info dict or None} for one wiki, up to BATCH_SIZE names."""
    titles = "|".join("File:" + n for n in names)
    url = (f"https://{wiki_host}/w/api.php?action=query&format=json&formatversion=2"
           f"&redirects=1&prop=imageinfo&iiprop=url|size|mime&titles={up.quote(titles)}")
    data = get_json(url)
    q = data.get("query", {})
    # map each requested title through normalization and redirects
    norm = {n["from"]: n["to"] for n in q.get("normalized", [])}
    redir = {r["from"]: r["to"] for r in q.get("redirects", [])}
    pages = {p["title"]: p for p in q.get("pages", [])}
    out = {}
    for n in names:
        t = "File:" + n
        t = norm.get(t, t)
        redirected_from = t if t in redir else None
        t = redir.get(t, t)
        p = pages.get(t)
        if not p or p.get("missing") or not p.get("imageinfo"):
            out[n] = None
            continue
        ii = p["imageinfo"][0]
        out[n] = {"title": p["title"], "redirected_from": redirected_from,
                  "original_url": ii.get("url", "").split("?")[0], "width": ii.get("width", ""),
                  "height": ii.get("height", ""), "mime": ii.get("mime", ""),
                  "page_url": f"https://{wiki_host}/wiki/" + up.quote(p["title"].replace(" ", "_"),
                                                                     safe="_(),!~*'.-:")}
    return out


# --------------------------------------------------------------------------
# Input / log
# --------------------------------------------------------------------------

def read_urls(path: Path, column):
    text = path.read_text(encoding="utf-8-sig")
    lines = [l for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    if not lines:
        return []
    first = lines[0]
    if not ("," in first and not first.lstrip().startswith("http")):
        return [l.strip() for l in lines]
    rows = list(csv.reader(io.StringIO("\n".join(lines))))
    header = rows[0]
    if column is not None:
        if column in header:
            idx = header.index(column)
        elif column.isdigit():
            idx = int(column)
        else:
            sys.exit(f"column {column!r} not found; columns are: {header}")
        data = rows[1:]
    else:
        hit = [i for i, h in enumerate(header) if "wikimedia.org" in h]
        if hit:
            idx, data = hit[0], rows
        else:
            data = rows[1:]
            counts = [sum("wikimedia.org" in (r[i] if i < len(r) else "") for r in data)
                      for i in range(len(header))]
            if not any(counts):
                sys.exit("no column with wikimedia.org URLs found; use --column")
            idx = counts.index(max(counts))
    return [r[idx].strip() for r in data if idx < len(r) and r[idx].strip()]


def write_results_log(log_path: Path, meta: dict, written, skipped_exists, skipped_other, errors, warnings):
    lines = [
        "thumb_to_file results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']} (duration {meta['duration']})",
        f"Input       : {meta['input']}",
        f"Output file : {meta['output']}",
        f"Verify (API): {meta['verify']}",
        f"URLs in input: {meta['total']}",
        "",
        "SUMMARY",
        f"  Total                                 : {meta['total']}",
        f"  Done this run (written)               : {len(written)}",
        f"  Already done (skipped, in output)     : {len(skipped_exists)}",
        f"  Skipped on purpose (not a file URL)   : {len(skipped_other)}",
        f"  Errors                                : {len(errors)}",
        f"  Warnings                              : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {url}\n    -> {page}" for url, page in written] or ["  (none)"]
    lines += ["", f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_exists)})"]
    lines += [f"  {url}" for url in skipped_exists] or ["  (none)"]
    lines += ["", f"SKIPPED ON PURPOSE: NOT A WIKIMEDIA UPLOAD/THUMB/FILE: URL ({len(skipped_other)})"]
    lines += [f"  {url}\n    {why}" for url, why in skipped_other] or ["  (none)"]
    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {url}\n    {err}" for url, err in errors] or ["  (none)"]
    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {url}\n    {msg}" for url, msg in warnings] or ["  (none)"]
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Wikimedia thumb URLs -> File: page + original URL.")
    ap.add_argument("urls", nargs="*", help="URLs to convert (otherwise read from --input)")
    ap.add_argument("--input", default="urls.txt", help="URL list or CSV (default: urls.txt)")
    ap.add_argument("--output", default="thumb-to-file.csv", help="Output CSV (default: thumb-to-file.csv)")
    ap.add_argument("--column", help="CSV column name or 0-based index holding the URLs")
    ap.add_argument("--no-verify", action="store_true", help="Parse only; make no API calls")
    ap.add_argument("--force", action="store_true", help="Redo URLs already in the output CSV")
    args = ap.parse_args()

    output_path = Path(args.output)
    if args.urls:
        urls, input_label = list(dict.fromkeys(args.urls)), "command line"
    else:
        input_path = Path(args.input)
        if not input_path.exists():
            print(f"Input file not found: {input_path}", file=sys.stderr)
            sys.exit(1)
        urls, input_label = list(dict.fromkeys(read_urls(input_path, args.column))), str(input_path)
    if not urls:
        print("No URLs found.", file=sys.stderr)
        sys.exit(1)

    done = set()
    if output_path.exists() and not args.force:
        with output_path.open(encoding="utf-8", newline="") as f:
            done = {r["input_url"] for r in csv.DictReader(f)}
    fresh = args.force or not output_path.exists() or output_path.stat().st_size == 0

    started = datetime.now()
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    written, skipped_exists, skipped_other, errors, warnings = [], [], [], [], []

    # 1) parse everything (no network)
    parsed = {}
    for url in urls:
        if url in done:
            skipped_exists.append(url)
            continue
        try:
            parsed[url] = parse_thumb_url(url)
        except SkipUrl as e:
            skipped_other.append((url, str(e)))
        except Exception as e:
            errors.append((url, f"could not parse: {e}"))

    out = output_path.open("w" if fresh else "a", encoding="utf-8", newline="")
    writer = csv.DictWriter(out, COLUMNS, extrasaction="ignore")
    if fresh:
        writer.writeheader()

    def emit(url, p, info, note=""):
        row = {"input_url": url, "file_name": p["file_name"], "file_page_url": p["file_page_url"],
               "original_url": p["original_url"], "verified": "no", "note": note}
        if info:
            row.update(file_name=info["title"].removeprefix("File:"), file_page_url=info["page_url"],
                       original_url=info["original_url"], verified="yes", width=info["width"],
                       height=info["height"], mime=info["mime"])
            if info["redirected_from"]:
                row["note"] = f"redirect from {info['redirected_from']}"
        writer.writerow(row)
        out.flush()
        written.append((url, row["file_page_url"]))
        print(f"{url}\n  -> {row['file_page_url']}")

    interrupted = False
    try:
        # 2) verify per wiki host in batches
        by_host = {}
        for url, p in parsed.items():
            by_host.setdefault(p["wiki_host"], []).append(url)
        for host, host_urls in by_host.items():
            for i in range(0, len(host_urls), BATCH_SIZE):
                chunk = host_urls[i:i + BATCH_SIZE]
                results = {}
                if not args.no_verify:
                    try:
                        results = verify_batch(host, list({parsed[u]["file_name"] for u in chunk}))
                    except Exception as e:
                        for u in chunk:
                            errors.append((u, f"API lookup failed: {e}"))
                        continue
                    time.sleep(BATCH_DELAY_SECONDS)
                for u in chunk:
                    p = parsed[u]
                    if args.no_verify:
                        emit(u, p, None, "not verified (--no-verify)")
                        continue
                    info = results.get(p["file_name"])
                    if info is None:
                        warnings.append((u, f"not found on {host} (deleted, or lives on another wiki); "
                                            "wrote the guessed URLs unverified"))
                        emit(u, p, None, "file not found via API")
                    else:
                        emit(u, p, info)
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted. Writing results log for what was processed so far.")
    finally:
        out.close()
        finished = datetime.now()
        write_results_log(
            log_path,
            {"started": started.strftime("%Y-%m-%d %H:%M:%S"),
             "finished": finished.strftime("%Y-%m-%d %H:%M:%S") + ("  (interrupted)" if interrupted else ""),
             "duration": str(finished - started).split(".")[0],
             "input": input_label, "output": str(output_path),
             "verify": "off" if args.no_verify else "on", "total": len(urls)},
            written, skipped_exists, skipped_other, errors, warnings,
        )

    print(f"\nDone: {len(written)} written, {len(skipped_exists)} already in output, "
          f"{len(skipped_other)} skipped, {len(errors)} failed.")
    print(f"Output: {output_path}")
    print(f"Results log: {log_path}")
    for url, err in errors:
        print(f"  ERROR {url}\n    {err}", file=sys.stderr)


if __name__ == "__main__":
    main()
