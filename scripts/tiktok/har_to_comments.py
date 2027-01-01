#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
har_to_comments.py - turn a Chrome DevTools HAR capture of TikTok comments into a de-duplicated CSV of comments and replies

What it does:
- Reads one or more HAR files (or folders of .har files) saved from the Chrome
  Network tab while scrolling a TikTok video's comments.
- Uses only the /api/comment/list/ and /api/comment/list/reply/ responses and
  ignores everything else. It makes no network requests.
- Writes one row per comment, de-duplicated by comment ID, with each comment's
  replies directly under it.
- Adds to the output CSV if it exists: comments already in it are kept as they
  are and only new ones are added (use --force to start the CSV again).
- Checks for gaps: pages TikTok offered that are not in the capture, requests
  with no saved response, and comments with replies that were not opened.
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped and errors, plus warnings.

Capture: DevTools > Network > Fetch/XHR, filter "comment/list", reload the page,
scroll to the last comment, open the replies, then right-click a row > Copy >
Copy all listed as HAR (sanitized), and paste it into a file ending in .har.
The request URLs in a HAR can hold session tokens. Do not commit or share it.

Google Sheets: comment and video IDs are too long for a number and get rounded.
On File > Import, untick "Convert text to numbers, dates, and formulas".

Usage:
    uv run scripts/tiktok/har_to_comments.py comments.har                  # -> tiktok-comments.csv
    uv run scripts/tiktok/har_to_comments.py one.har two.har -o out.csv    # several captures, one CSV
    uv run scripts/tiktok/har_to_comments.py captures/                     # every .har in a folder
    uv run scripts/tiktok/har_to_comments.py comments.har --force          # rebuild the CSV from scratch
"""

import argparse
import base64
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

COLUMNS = ["type", "comment_id", "parent_id", "video_id", "author", "nickname", "text",
           "likes", "reply_count", "created_utc", "video_url", "profile_url"]


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def expand(inputs):
    """Turn files and folders into a list of files."""
    files = []
    for item in inputs:
        path = Path(item)
        files += sorted(path.glob("*.har")) if path.is_dir() else [path]
    return list(dict.fromkeys(files))


def body_json(entry):
    """Return the JSON body of one HAR entry, or raise ValueError saying why not."""
    response = entry.get("response") or {}
    content = response.get("content") or {}
    text = content.get("text")
    if not text:
        raise ValueError(f"no response body saved (HTTP status {response.get('status')})")
    if content.get("encoding") == "base64":
        text = base64.b64decode(text).decode("utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("response is not a JSON object")
    if as_int(data.get("status_code")) != 0:
        raise ValueError(f"TikTok error {data.get('status_code')}: {data.get('status_msg') or 'no message'}")
    return data


def make_row(comment, video_id, parent_id):
    user = comment.get("user") or {}
    handle = user.get("unique_id") or ""
    created = as_int(comment.get("create_time"))
    return {
        "type": "reply" if parent_id else "comment",
        "comment_id": str(comment["cid"]),
        "parent_id": parent_id,
        "video_id": str(comment.get("aweme_id") or video_id),
        "author": handle,
        "nickname": user.get("nickname") or "",
        "text": comment.get("text") or "",
        "likes": as_int(comment.get("digg_count")),
        "reply_count": as_int(comment.get("reply_comment_total")),
        "created_utc": datetime.fromtimestamp(created, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if created else "",
        "video_url": (comment.get("share_info") or {}).get("url") or "",
        "profile_url": f"https://www.tiktok.com/@{handle}" if handle else "",
    }


def rows_from(comments, video_id, parent_id=""):
    """Yield a row per comment, including the reply previews nested inside it."""
    for comment in comments or []:
        if not isinstance(comment, dict) or not comment.get("cid"):
            continue
        reply_id = str(comment.get("reply_id") or "0")
        parent = parent_id or ("" if reply_id == "0" else reply_id)
        yield make_row(comment, video_id, parent)
        yield from rows_from(comment.get("reply_comment"), video_id, parent or str(comment["cid"]))


def in_thread_order(rows):
    """Comments in the order found, each followed by its replies, oldest first."""
    replies = {}
    for row in rows.values():
        if row["parent_id"]:
            replies.setdefault(row["parent_id"], []).append(row)
    ordered = []
    for row in rows.values():
        if not row["parent_id"]:
            ordered.append(row)
            ordered += sorted(replies.pop(row["comment_id"], []), key=lambda r: r["created_utc"])
    for orphans in replies.values():
        ordered += sorted(orphans, key=lambda r: r["created_utc"])
    return ordered


def find_gaps(pages, rows):
    """Warnings for anything the capture shows is missing."""
    warnings = []
    for (video_id, parent_id), info in pages.items():
        label = f"video {video_id}" + (f", replies to comment {parent_id}" if parent_id else ", comments")
        if not parent_id and info["loaded"] and 0 not in info["loaded"]:
            warnings.append((label, "the first page is missing; reload the video page with DevTools already open"))
        for cursor in sorted(info["offered"] - info["loaded"]):
            warnings.append((label, f"more were available from position {cursor} but are not in the capture"))
    captured = {}
    for row in rows.values():
        if row["parent_id"]:
            captured[row["parent_id"]] = captured.get(row["parent_id"], 0) + 1
    for row in rows.values():
        have, total = captured.get(row["comment_id"], 0), as_int(row["reply_count"])
        if not row["parent_id"] and have < total:
            warnings.append((f"comment {row['comment_id']} by @{row['author']}",
                             f"{have} of {total} replies captured; open \"View replies\" to get the rest"))
    for parent in captured:
        if parent not in rows:
            warnings.append((f"comment {parent}", "its replies were captured but the comment itself was not"))
    return warnings


def write_log(path, started, inputs, output, counts, sections):
    finished = datetime.now()
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.1f}s)",
             f"Input       : {', '.join(map(str, inputs))}",
             f"Output      : {output}", "", "SUMMARY"]
    width = max(len(name) for name, _ in counts)
    lines += [f"  {name:<{width}} : {n}" for name, n in counts]
    for title, items in sections:
        lines += ["", f"{title} ({len(items)})"]
        for item, detail in items:
            lines += [f"  {item}", f"      {detail}"]
        if not items:
            lines.append("  (none)")
    # "x" refuses to overwrite an earlier log from the same second.
    base, n = path, 2
    while True:
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            return path
        except FileExistsError:
            path = base.with_name(f"{base.stem}-{n}.txt")
            n += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("har", nargs="+", help="HAR files, or folders holding .har files")
    parser.add_argument("-o", "--output", default="tiktok-comments.csv", help="output CSV (default: %(default)s)")
    parser.add_argument("--force", action="store_true", help="ignore the existing CSV and rebuild it")
    args = parser.parse_args()

    started = datetime.now()
    output = Path(args.output)
    rows, written, already, ignored, errors = {}, [], {}, [], []
    pages = {}
    existing_ok = True

    if output.exists() and not args.force:
        try:
            with open(output, newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames != COLUMNS:
                    raise ValueError("its columns are not the ones this script writes")
                rows = {row["comment_id"]: row for row in reader}
        except (OSError, ValueError, csv.Error) as e:
            existing_ok = False
            errors.append((str(output), f"existing CSV left untouched, nothing written: {e}. Use -o or --force."))
    before = set(rows)

    files = expand(args.har)
    if not files:
        errors.append((", ".join(args.har), "no .har files found"))
    requests = 0
    for path in files:
        try:
            har = json.loads(path.read_text(encoding="utf-8-sig"))
            entries = har["log"]["entries"]
            if not isinstance(entries, list):
                raise ValueError("log.entries is not a list")
        except (OSError, ValueError, KeyError, TypeError) as e:
            errors.append((str(path), f"not a readable HAR file: {type(e).__name__}: {e}"))
            continue
        other = found = 0
        for number, entry in enumerate(entries, 1):
            label = f"{path} request {number}"
            try:
                url = urlsplit(entry["request"]["url"])
                if "/api/comment/list" not in url.path:
                    other += 1
                    continue
                if entry["request"].get("method") == "OPTIONS":
                    other += 1
                    continue
                found += 1
                requests += 1
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                is_reply = "/reply" in url.path
                video_id = query.get("item_id" if is_reply else "aweme_id") or "unknown"
                parent_id = (query.get("comment_id") or "unknown") if is_reply else ""
                cursor = as_int(query.get("cursor"))
                label += f" ({'replies to ' + parent_id if is_reply else 'comments'}, position {cursor})"
                data = body_json(entry)
                page_rows = list(rows_from(data.get("comments"), video_id, parent_id))
                info = pages.setdefault((video_id, parent_id), {"loaded": set(), "offered": set()})
                info["loaded"].add(cursor)
                if as_int(data.get("has_more")) and data.get("cursor") is not None:
                    info["offered"].add(as_int(data["cursor"]))
                new = 0
                for row in page_rows:
                    cid = row["comment_id"]
                    if cid in before:
                        already[cid] = (f"{row['type']} {cid} by @{row['author']}", "kept as it was")
                    elif cid not in rows:
                        rows[cid] = row
                        new += 1
                written.append((label, f"{len(page_rows)} comments and replies in the response, {new} new"))
            except Exception as e:  # one bad request must never stop the run
                errors.append((label, f"{type(e).__name__}: {e}"))
        if other:
            ignored.append((str(path), f"{other} other requests ignored"))
        if not found:
            errors.append((str(path), "no /api/comment/list/ requests in this file"))

    warnings = find_gaps(pages, rows)
    ordered = in_thread_order(rows)
    added = [r for r in ordered if r["comment_id"] not in before]
    saved = False
    if added and existing_ok:
        temp = output.with_name(output.name + ".tmp")
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            with open(temp, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, COLUMNS)
                writer.writeheader()
                writer.writerows(ordered)
            os.replace(temp, output)
            saved = True
        except OSError as e:
            errors.append((str(output), f"could not write the CSV: {e}"))
    if not saved:
        added = []

    done = [(f"{r['type']} {r['comment_id']} by @{r['author']}", " ".join(r["text"].split())[:100] or "(no text)")
            for r in added]
    n_comments = sum(r["type"] == "comment" for r in added)
    log = write_log(
        Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt"), started, files or args.har, output,
        [("Total comment requests read", requests),
         ("Written this run", f"{len(added)} ({n_comments} comments, {len(added) - n_comments} replies)"),
         ("Already in output (skipped)", len(already)),
         ("Files with other requests skipped", len(ignored)),
         ("Errors", len(errors)),
         ("Warnings", len(warnings))],
        [("SUCCESSFUL: WRITTEN", done),
         ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", list(already.values())),
         ("REQUESTS READ", written),
         ("SKIPPED ON PURPOSE: NOT A COMMENT REQUEST", ignored),
         ("ERRORS", errors),
         ("WARNINGS", warnings)])

    print(f"{n_comments} comments and {len(added) - n_comments} replies added"
          + (f" to {output}" if saved else "") + f" ({len(already)} already there)")
    print(f"{len(errors)} errors, {len(warnings)} warnings")
    print(f"Log: {log}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
