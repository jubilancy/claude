#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["artvee-scraper>=4", "beautifulsoup4", "requests"]
# ///
"""
artvee_urls.py - Run artvee-scraper on a list of Artvee URLs (books, artists, searches, single pictures).

What it does:
- https://github.com/zduclos/artvee-scraper can only scrape whole categories.
  This script reuses its client (parsing, retries, image download) for any
  Artvee listing page: /books/..., /artist/..., /c/..., /collection/...,
  searches (/main/?s=...), user collections (/s_collection/...), and for
  single pictures (/dl/...).
- Reads every page of each listing, 70 items at a time (--limit N stops
  after the first N items of each listing).
- Saves each picture as <out>/<listing slug>/<artwork slug>.jpg (Artvee's
  standard-size download, up to 1800 px on the long side) and one CSV per listing.
- Pictures already on disk are not downloaded again (use --force to redo them).
- Downloads 3 pictures at a time (--workers); keep it low to be polite to Artvee.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/artvee/artvee_urls.py https://artvee.com/books/modern-book-illustrators-and-their-work/
    uv run scripts/artvee/artvee_urls.py --input urls.txt --out artvee    # one URL per line, # comments ok
    uv run scripts/artvee/artvee_urls.py --input urls.txt --no-images     # CSV only
    uv run scripts/artvee/artvee_urls.py "https://artvee.com/main/?s=paris" --limit 500
"""

import argparse
import csv
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from artvee_scraper.artvee_client import ArtveeClient
from artvee_scraper.artwork import CategoryType
from bs4 import BeautifulSoup

PER_PAGE = 70
DELAY_SECONDS = 0.5  # polite pause after each request
COLUMNS = ["listing_url", "listing_title", "listing_details", "position", "title", "date", "artist",
           "origin", "category", "page_url", "artist_url", "image_url", "thumbnail_url", "width",
           "height", "file_size", "largest_size", "largest_file_size", "file"]


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def slug_for(url: str) -> str:
    """Name for the CSV and the picture folder."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    if "s" in query:
        words = ["search", *query["s"], *query.get("_categories", [])]
    else:
        words = parts.path.strip("/").split("/")[-1:]
        if parts.path.startswith("/s_collection/"):
            words = ["collection", *words]
    return re.sub(r"[^\w]+", "-", " ".join(words).lower()).strip("-")


def get_soup(client: ArtveeClient, url: str, params: dict) -> BeautifulSoup:
    resp = client._session.get(url, params=params, timeout=(5, 30))
    resp.raise_for_status()
    time.sleep(DELAY_SECONDS)
    return BeautifulSoup(resp.content.decode("utf-8"), "html.parser")


def parse_item(item, listing: dict, position: int) -> dict:
    bottom = item.find("div", class_="product-element-bottom")
    if not bottom.find("div", class_="tbmc linko"):  # user collections use another class
        bottom.find("div", class_="linko")["class"] = ["tbmc", "linko"]
    # The library wants a category from its fixed list; the real one is read below.
    art = ArtveeClient._parse_artist_metadata(bottom, CategoryType.ILLUSTRATION)
    img = ArtveeClient._parse_image_metadata(bottom)
    if not img.source_url:
        raise ValueError("no image key on the listing page")
    sizes = json.loads(bottom.find("div", class_="linko")["data-sk"])
    cats = bottom.find("div", class_="woodmart-product-cats")
    artist_link = bottom.select_one(".woodmart-product-brands-links a")
    thumb = item.select_one(".product-element-top img")
    return {**listing, "position": position, "title": clean(art.title),
            "date": "" if art.date == "n.d." else art.date,
            "artist": clean(art.artist), "origin": clean(art.origin),
            "category": clean(cats.get_text(" ")) if cats else "",
            "page_url": art.url, "artist_url": artist_link["href"] if artist_link else "",
            "image_url": img.source_url, "thumbnail_url": thumb.get("src", "") if thumb else "",
            "width": img.width, "height": img.height,
            "file_size": f"{img.file_size:g} {img.file_size_unit}" if img.file_size else "",
            "largest_size": sizes.get("hdlimagesize", ""),
            "largest_file_size": sizes.get("hdlfilesize", ""),
            "resource": art.resource, "_img": img}


def read_single(client: ArtveeClient, url: str) -> list:
    """One /dl/ page: rebuild the listing markup from it, so parse_item can read it."""
    page = get_soup(client, url, {})
    title = page.select_one("h1.product_title a")
    artist = page.select_one(".summary-inner .woodmart-product-brands-links")
    image = page.select_one(".product-image-wrap img")
    standard = page.select_one(".dl_med .media-heading")
    if not (title and image and standard):
        raise ValueError("no picture found on the page")
    key = image["src"].rsplit("/", 1)[-1].removesuffix(".jpg")
    text = clean(standard.get_text(" "))
    size = re.search(r"\d+ x \d+px", text)
    file_size = re.search(r"Size: ([\d.]+ \w+)", text)
    largest, largest_file = page.select_one(".hdldi"), page.select_one(".hdlsi")
    sizes = {"sk": key, "sdlimagesize": size[0] if size else "", "sdlfilesize": file_size[1] if file_size else "",
             "hdlimagesize": clean(largest.get_text()) if largest else "",
             "hdlfilesize": clean(largest_file.get_text()) if largest_file else ""}
    item = BeautifulSoup(
        f'<div><div class="product-element-top"><img src="https://mdl.artvee.com/ft/{key}.jpg"></div>'
        f'<div class="product-element-bottom"><div class="tbmc linko"><h3 class="product-title"></h3></div></div></div>',
        "html.parser")
    item.select_one(".linko")["data-sk"] = json.dumps(sizes)
    item.h3.append(title)
    if artist:
        item.select_one(".product-element-bottom").append(artist)
    listing = {"listing_url": url, "listing_title": "Single pictures", "listing_details": ""}
    return [parse_item(item, listing, 1)]


def read_listing(client: ArtveeClient, url: str, warnings: list, errors: list, limit: int = 0) -> list:
    parts = urlsplit(url)
    base = url.split("?")[0].split("#")[0].rstrip("/")
    query = parse_qs(parts.query)
    is_search, is_user = "s" in query, parts.path.startswith("/s_collection/")

    def page_soup(page: int) -> BeautifulSoup:
        if is_search:
            return get_soup(client, base + "/", {**query, "_per_page": PER_PAGE, "_paged": page})
        if is_user:
            return get_soup(client, f"{base}/{page}/" if page > 1 else base + "/", {})
        address = f"{base}/page/{page}/" if page > 1 else base + "/"
        return get_soup(client, address, {"per_page": PER_PAGE, "orderby": "title_asc"})

    soup = page_soup(1)
    if is_search:
        found = re.search(r'"total_rows":(\d+)', str(soup))
    elif is_user:
        found = re.search(r"([\d,]+) Items?\b", str(soup.select_one(".snax-collection-item-count") or ""))
    else:
        found = soup.find("p", class_="woocommerce-result-count")
        found = re.search(r"([\d,]+)", found.get_text()) if found else None
    if not found:
        raise ValueError("no item count found; is this an Artvee listing page?")
    total = int(found[1].replace(",", ""))
    wanted = min(total, limit) if limit else total
    head = soup.select_one(".page-title")
    h1 = head.find("h1") if head else None
    title = clean(h1.get_text(" ")) if h1 else base.rsplit("/", 1)[-1]
    if is_search:
        title = "Search: " + " / ".join([*query["s"], *query.get("_categories", [])])
        head = None
    for button in head.select(".wpw-fp-follow-btn-wrapper") if head else []:
        button.decompose()  # the "Follow" button on artist pages
    details = clean(head.get_text(" ")).removeprefix(title).strip() if head else ""
    listing = {"listing_url": url if is_search else base + "/", "listing_title": title,
               "listing_details": details}
    per_page = 20 if is_user else PER_PAGE

    rows, seen, position = [], set(), 0
    for page in range(1, math.ceil(wanted / per_page) + 1):
        try:
            if page > 1:
                soup = page_soup(page)
        except Exception as exc:
            errors.append((f"{url} page {page}", str(exc)))
            continue
        for item in soup.select(".product-grid-item"):
            if position >= wanted:
                break
            position += 1
            try:
                row = parse_item(item, listing, position)
            except Exception as exc:
                errors.append((f"{url} item {position}", f"could not read it: {exc!r}"))
                continue
            if row["page_url"] in seen:
                warnings.append((row["page_url"], "listed twice; kept once"))
                continue
            seen.add(row["page_url"])
            rows.append(row)
    if len(rows) != total:
        why = f" (--limit {limit})" if wanted < total else ""
        warnings.append((url, f"Artvee says {total} items, {len(rows)} were read{why}"))
    return rows


def save_image(client: ArtveeClient, row: dict, folder: Path, force: bool) -> bool:
    """Returns True if downloaded, False if it was already there."""
    name = re.sub(r"[^\w\-]+", "-", row["resource"])[:150] + ".jpg"
    path = folder / name
    row["file"] = f"{folder.name}/{name}"
    if path.exists() and path.stat().st_size and not force:
        return False
    raw = client.get_image(row["_img"])
    time.sleep(DELAY_SECONDS)
    if not raw.startswith(b"\xff\xd8"):
        raise ValueError(f"not a JPEG ({len(raw)} bytes)")
    tmp = path.with_suffix(".part")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return True


def section(title: str, items: list) -> list:
    lines = ["", f"{title} ({len(items)})"]
    return lines + ([f"  {a}\n    {b}" for a, b in items] or ["  (none)"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="*", help="Artvee listing URLs")
    ap.add_argument("--input", type=Path, help="text file with one URL per line")
    ap.add_argument("--out", type=Path, default=Path("artvee"), help="output folder (default: ./artvee)")
    ap.add_argument("--no-images", action="store_true", help="write the CSV only")
    ap.add_argument("--limit", type=int, default=0, help="read only the first N items of each listing")
    ap.add_argument("--force", action="store_true", help="download pictures again")
    ap.add_argument("--workers", type=int, default=3, help="pictures to download at once (default: 3)")
    args = ap.parse_args()

    urls = list(args.urls)
    if args.input:
        urls += [s for line in args.input.read_text(encoding="utf-8").splitlines()
                 if (s := line.strip()) and not s.startswith("#")]
    urls = list(dict.fromkeys(urls))
    if not urls:
        ap.error("give at least one URL, or --input FILE")

    started = datetime.now()
    client = ArtveeClient(read_timeout=60, max_attempts=5)
    done, already, skipped, errors, warnings, outputs, total = [], [], [], [], [], [], 0

    for url in urls:
        parts = urlsplit(url)
        if parts.netloc.removeprefix("www.") != "artvee.com" or parts.path.endswith(".xml"):
            skipped.append((url, "not an Artvee listing page"))
            continue
        try:
            if parts.path.startswith("/dl/"):
                rows = read_single(client, url)
            else:
                rows = read_listing(client, url, warnings, errors, args.limit)
        except Exception as exc:
            errors.append((url, str(exc)))
            continue
        total += len(rows)
        slug = slug_for(url)
        folder = args.out / slug
        folder.mkdir(parents=True, exist_ok=True)
        print(f"{url}: {len(rows)} items")
        if args.no_images:
            done += [(r["page_url"], f"{r['title']} (no image download)") for r in rows]
        else:
            with ThreadPoolExecutor(max(1, args.workers)) as pool:
                jobs = [(r, pool.submit(save_image, client, r, folder, args.force)) for r in rows]
                for n, (row, job) in enumerate(jobs, 1):
                    try:
                        (done if job.result() else already).append((row["page_url"], row["file"]))
                    except Exception as exc:
                        row["file"] = ""
                        errors.append((row["page_url"], f"image failed: {exc}"))
                    if n % 25 == 0:
                        print(f"  {n}/{len(rows)}", flush=True)
        out_csv = args.out / f"{slug}.csv"
        with out_csv.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, COLUMNS, extrasaction="ignore", restval="")
            writer.writeheader()
            writer.writerows(rows)
        outputs.append(str(out_csv))

    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    lines = ["artvee_urls results log",
             f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({str(finished - started).split('.')[0]})",
             f"Input       : {args.input or 'command line'} ({len(urls)} URLs)",
             f"Output      : {', '.join(outputs) or '(none)'}", "", "SUMMARY",
             f"  Total items            : {total}",
             f"  Done this run          : {len(done)}",
             f"  Skipped (already saved): {len(already)}",
             f"  Skipped on purpose     : {len(skipped)}",
             f"  Errors                 : {len(errors)}",
             f"  Warnings               : {len(warnings)}"]
    lines += section("SUCCESSFUL: WRITTEN", done)
    lines += section("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already)
    lines += section("SKIPPED ON PURPOSE: NOT AN ARTVEE LISTING PAGE", skipped)
    lines += section("ERRORS", errors)
    lines += section("WARNINGS", warnings)
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[6:13]))
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
