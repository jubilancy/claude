#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["gallery-dl"]
# ///
"""flickr_covers.py - book cover photos from Flickr searches as CollectionBuilder-CSV rows

Usage:
    uv run scripts/books/flickr_covers.py "https://www.flickr.com/search/?text=penguin+paperback+1960s"
    uv run scripts/books/flickr_covers.py URL URL --limit 60 --title-match "penguin|pelican"

Takes any Flickr search, album or user URLs that gallery-dl reads (no API key). The
licence comes from Flickr's oEmbed endpoint; photos without one are marked
"Copyright not evaluated". date is filled only when the title, description or tags state
a year. Writes flickr-covers.csv and results-log-{YYYY-MM-DD_HHMMSS}.txt in the current
folder.
"""
import argparse, csv, datetime, json, re, subprocess, sys, urllib.parse, urllib.request


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "book-covers-script"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--limit", type=int, default=80)
    ap.add_argument("--title-match")
    args = ap.parse_args()
    start = datetime.datetime.now()
    log = f"results-log-{start:%Y-%m-%d_%H%M%S}.txt"
    rows, written, repeats, skipped, errors = [], [], [], [], []
    seen = set()
    for source in args.urls:
        try:
            cmd = [sys.executable, "-m", "gallery_dl", "-j", "--range", f"1-{args.limit}", source]
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=900).stdout
            found = [x[-1] for x in json.loads(out) if x[0] == 3]
            if not found:
                errors.append((source, "no photos returned"))
        except Exception as e:
            errors.append((source, str(e)))
            continue
        for d in found:
            pid = str(d.get("id"))
            owner = d.get("owner") or {}
            user = owner.get("path_alias") or owner.get("nsid") or ""
            page = f"https://www.flickr.com/photos/{user}/{pid}"
            title = str(d.get("title") or "").strip()
            if pid in seen:
                repeats.append((page, title))
                continue
            seen.add(pid)
            if args.title_match and not re.search(args.title_match, title, re.I):
                skipped.append((page, f"title does not match: {title}"))
                continue
            try:
                info = get("https://www.flickr.com/services/oembed/?format=json&url=" + urllib.parse.quote(page, safe=""))
                lic, lic_url = info.get("license", ""), info.get("license_url", "")
                text = " ".join(str(d.get(k) or "") for k in ("title", "description", "tags"))
                year = re.search(r"\b(19[3-9]\d)\b", text)
                rows.append([f"flickr_{pid}", title, info.get("author_name", user), year.group(1) if year else "",
                             page, d.get("url", ""), info.get("thumbnail_url", ""),
                             lic or "Copyright not evaluated",
                             lic_url or "http://rightsstatements.org/vocab/CNE/1.0/"])
                written.append((page, title))
            except Exception as e:
                errors.append((page, str(e)))
    with open("flickr-covers.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["objectid", "title", "uploader", "date", "source", "object_location",
                    "image_thumb", "rights", "rightsstatement"])
        w.writerows(rows)
    end = datetime.datetime.now()
    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
             f"Input : {' '.join(args.urls)}", "Output: flickr-covers.csv", "", "SUMMARY",
             f"  total: {len(written) + len(repeats) + len(skipped) + len(errors)}",
             f"  done this run: {len(written)}", f"  already done (skipped): {len(repeats)}",
             f"  skipped on purpose: {len(skipped)}", f"  errors: {len(errors)}"]
    for head, items in (("SUCCESSFUL: WRITTEN", written), ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", repeats),
                        ("SKIPPED ON PURPOSE: title filter", skipped), ("ERRORS", errors), ("WARNINGS", [])):
        lines += ["", f"{head} ({len(items)})"]
        lines += [f"  {a}\n      {b}" for a, b in items] or ["  (none)"]
    with open(log, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"{len(written)} written, {len(skipped)} skipped, {len(errors)} errors\nLog: {log}")


if __name__ == "__main__":
    main()
