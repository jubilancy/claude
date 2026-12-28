# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "patchright>=1.50",
#     "python-dotenv>=1.0",
# ]
# ///
"""
rp-downloader.py - export Rawpixel image metadata to a CSV (no images are downloaded).

Reads URLs from urls.txt (one per line, '#' for comments). Each URL may be a
search page, board/collection, or single image link. Listing pages are scrolled
to the bottom so lazy-loaded images are collected before metadata is read.

Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/rawpixel/rp-downloader.py
    uv run scripts/rawpixel/rp-downloader.py --urls my-urls.txt --headless
"""
import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from dotenv import load_dotenv
from patchright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
SESSION_COOKIE = os.getenv("RAWPIXEL_SESSION_COOKIE", "")

CSV_FIELDS = [
    "imageId", "title", "artist", "license", "description", "tags", "date",
    "dimensions", "file_format", "collection", "category", "source_credit",
    "preview_url", "download_url", "url", "source_url", "raw_json_ld",
]
IMAGE_ID_RE = re.compile(r"/image/(\d+)")
DIM_RE = re.compile(r"\b(\d{2,5}\s*[x×]\s*\d{2,5}(?:\s*px)?)\b", re.I)
FMT_RE = re.compile(r"\b(JPG|JPEG|PNG|SVG|TIFF|TIF|PSD|WEBP|EPS|PDF)\b", re.I)


def parse_cookies(raw: str) -> list[dict]:
    """Parse 'NAME=value' or a full 'a=1; b=2' cookie header into Playwright
    cookies. Tolerates stray quotes/whitespace; skips malformed pieces."""
    cookies = []
    for part in raw.strip().strip("\"'").split(";"):
        name, _, value = part.strip().partition("=")
        name, value = name.strip(), value.strip().strip("\"'")
        if name and value and re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            cookies.append({"name": name, "value": value,
                            "domain": ".rawpixel.com", "path": "/"})
    return cookies


def read_urls(path: Path) -> list[str]:
    urls: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    return list(dict.fromkeys(urls))  # de-duplicate, keep order


def is_single_image(url: str) -> bool:
    return bool(IMAGE_ID_RE.match(urlparse(url).path))


def normalize_image_url(href: str) -> str:
    p = urlparse(href)
    return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))


def apply_search_filters(url: str) -> str:
    """Ensure /search URLs include $publicdomain and #notaigenerated in `path`."""
    p = urlparse(url)
    if not p.path.rstrip("/").endswith("/search"):
        return url
    qs = parse_qs(p.query, keep_blank_values=True)
    parts = [x for x in qs.get("path", [""])[0].split("|") if x]
    for token in ("$publicdomain", "#notaigenerated"):
        if token not in parts:
            parts.append(token)
    qs["path"] = ["|".join(parts)]
    return urlunparse((p.scheme, p.netloc, p.path, p.params,
                       urlencode(qs, doseq=True), p.fragment))


def wait_for_cloudflare(page: Page, headless: bool = False, timeout: int = 10) -> None:
    """Wait until Cloudflare's 'Just a moment...' Turnstile page clears."""
    deadline = time.time() + timeout
    while "just a moment" in (page.title() or "").lower() and time.time() < deadline:
        page.wait_for_timeout(1000)
    if "just a moment" in (page.title() or "").lower():
        if headless:
            raise RuntimeError(
                "Blocked by Cloudflare in --headless mode. "
                "Re-run without --headless to refresh .chrome-profile."
            )
        print("      ⚠️  Cloudflare Turnstile detected. Solve it in the browser window, then press Enter...")
        input()


def dismiss_cookie_consent(page: Page) -> bool:
    selectors = [
        'button:has-text("Accept")', 'button:has-text("Agree")',
        'button:has-text("I agree")', 'button:has-text("I Accept")',
        'button:has-text("OK")', 'button:has-text("Got it")',
        '[class*="accept"]', '[class*="agree"]', "#qc-cmp2-ui button",
    ]
    try:
        page.wait_for_timeout(1000)
        for sel in selectors:
            button = page.locator(sel).first
            if button.count() > 0:
                button.click(timeout=5000)
                print("      ⓘ Dismissed cookie consent modal")
                page.wait_for_timeout(500)
                return True
    except Exception:
        pass
    return False


def collect_image_links(page: Page) -> list[str]:
    hrefs = page.eval_on_selector_all(
        'a[href*="/image/"]', "els => els.map(e => e.href)")
    return [normalize_image_url(h) for h in hrefs if IMAGE_ID_RE.search(h)]


def scroll_to_bottom(page: Page, pause: float = 2.0, patience: int = 6,
                     max_rounds: int = 1000) -> None:
    """Scroll until neither page height nor image-link count grows for
    `patience` consecutive rounds (handles lazy-loaded / infinite scroll)."""
    stable = 0
    last_height, last_count = -1, -1
    for i in range(max_rounds):
        page.evaluate("window.scrollBy(0, -200)")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(int(pause * 1000))
        more = page.locator('button:has-text("Load more"), button:has-text("Show more")')
        if more.count() > 0:
            try:
                more.first.click(timeout=2000)
                page.wait_for_timeout(1500)
            except Exception:
                pass
        height = page.evaluate("document.body.scrollHeight")
        count = len(set(collect_image_links(page)))
        if height == last_height and count == last_count:
            stable += 1
            if stable >= patience:
                break
        else:
            stable = 0
        last_height, last_count = height, count
        if i % 5 == 4:
            print(f"      … scrolled, {count} images so far")


def with_page_param(url: str, n: int) -> str:
    p = urlparse(url)
    q = [kv for kv in p.query.split("&") if kv and not kv.startswith("page=")]
    q.insert(0, f"page={n}")
    return urlunparse((p.scheme, p.netloc, p.path, p.params, "&".join(q), p.fragment))


def find_next_button(page: Page, next_page: int):
    selectors = [
        'a[rel="next"]',
        'a[aria-label*="Next" i]',
        'button[aria-label*="Next" i]',
        'a:has-text("Next")',
        'button:has-text("Next")',
        f'a[href*="page={next_page}"]',
    ]
    for sel in selectors:
        loc = page.locator(sel).first
        if loc.count() > 0 and loc.is_visible():
            return loc
    return None


def collect_listing(page: Page, url: str, headless: bool = False,
                    max_clicks: int = 5) -> tuple[str, list[str]]:
    """Return (title, image_links) for a search/board/collection URL."""
    links: dict[str, None] = {}
    title = ""
    current = apply_search_filters(url)
    page_no = 1
    need_goto = True
    while page_no <= max_clicks + 1:
        if need_goto:
            print(f"📄 Loading {current}")
            page.goto(current, wait_until="domcontentloaded", timeout=60000)
            wait_for_cloudflare(page, headless=headless)
            page.wait_for_timeout(2000)
            dismiss_cookie_consent(page)
        if not title:
            title = page.title().split("|")[0].split(" - ")[0].strip()
        scroll_to_bottom(page)
        found = collect_image_links(page)
        new = [l for l in found if l not in links]
        print(f"   Page {page_no}: found {len(set(found))} images ({len(new)} new)")
        if not new:
            break
        links.update(dict.fromkeys(new))
        if page_no > max_clicks:
            break
        next_page = page_no + 1
        nxt = find_next_button(page, next_page)
        if nxt is not None:
            href = nxt.get_attribute("href")
            if href:
                current = urljoin(page.url, href)
                need_goto = True
            else:
                try:
                    nxt.click(timeout=5000)
                    page.wait_for_timeout(2500)
                    wait_for_cloudflare(page, headless=headless)
                    need_goto = False
                except Exception:
                    break
        elif urlparse(current).path.rstrip("/").endswith("/search"):
            current = with_page_param(current, next_page)
            need_goto = True
        else:
            break
        page_no = next_page
    return title or "rawpixel-download", list(links)


def extract_json_ld(page: Page) -> list[dict]:
    blocks: list[dict] = []
    try:
        scripts = page.eval_on_selector_all(
            'script[type="application/ld+json"]', "els => els.map(e => e.textContent)"
        )
        for raw in scripts:
            if not raw:
                continue
            try:
                data = json.loads(raw)
                if isinstance(data, list):
                    blocks.extend(d for d in data if isinstance(d, dict))
                elif isinstance(data, dict):
                    blocks.append(data)
            except Exception:
                pass
    except Exception:
        pass
    return blocks


def extract_metadata(page: Page, image_url: str, image_id: str) -> dict:
    record = dict.fromkeys(CSV_FIELDS, "")
    record.update(imageId=image_id, url=image_url)
    try:
        json_ld = extract_json_ld(page)
        if json_ld:
            record["raw_json_ld"] = json.dumps(json_ld, ensure_ascii=False)[:2000]
            for item in json_ld:
                if not record["title"] and item.get("name"):
                    record["title"] = str(item["name"]).strip()
                if not record["description"] and item.get("description"):
                    record["description"] = str(item["description"]).strip()[:1000]
                if not record["date"] and (item.get("datePublished") or item.get("dateCreated")):
                    record["date"] = str(item.get("datePublished") or item.get("dateCreated")).strip()
                if not record["license"] and item.get("license"):
                    record["license"] = str(item["license"]).strip()
                if not record["file_format"] and item.get("encodingFormat"):
                    record["file_format"] = str(item["encodingFormat"]).strip()
                if not record["dimensions"] and item.get("width") and item.get("height"):
                    record["dimensions"] = f"{item['width']}x{item['height']}"
                if not record["source_credit"] and item.get("creditText"):
                    record["source_credit"] = str(item["creditText"]).strip()
                if not record["artist"] and item.get("creator"):
                    creator = item["creator"]
                    if isinstance(creator, dict):
                        record["artist"] = str(creator.get("name", "")).strip()
                    elif isinstance(creator, list) and creator:
                        first = creator[0]
                        record["artist"] = str(first.get("name", first) if isinstance(first, dict) else first).strip()
                    else:
                        record["artist"] = str(creator).strip()
                if not record["tags"] and item.get("keywords"):
                    kw = item["keywords"]
                    record["tags"] = ", ".join(kw) if isinstance(kw, list) else str(kw)

        if not record["title"]:
            record["title"] = page.title().split("|")[0].strip()

        if not record["artist"]:
            try:
                record["artist"] = (page.locator(
                    'a[href*="/artists/"], [class*="artist"], [class*="creator"]'
                ).first.text_content(timeout=2000) or "").strip()
            except Exception:
                pass

        body = page.text_content("body") or ""
        body_lower = body.lower()

        if not record["license"]:
            if "cc0" in body_lower:
                record["license"] = "CC0"
            elif "public domain" in body_lower:
                record["license"] = "Public Domain"
            elif "u.s. government" in body_lower:
                record["license"] = "U.S. Government Works"

        if not record["description"]:
            try:
                el = page.locator('[class*="description"], meta[name="description"]').first
                if el.count() > 0:
                    is_meta = el.evaluate("e => e.tagName === 'META'")
                    desc = el.get_attribute("content") if is_meta else el.text_content(timeout=2000)
                    record["description"] = (desc or "").strip()[:1000]
            except Exception:
                pass

        if not record["tags"]:
            try:
                tags = []
                for el in page.locator(
                    '[class*="tag"], [class*="keyword"], a[href*="/search?"]'
                ).all()[:25]:
                    text = (el.text_content() or "").strip()
                    if 0 < len(text) < 40 and text not in tags:
                        tags.append(text)
                record["tags"] = ", ".join(tags)[:500]
            except Exception:
                pass

        if not record["date"]:
            try:
                el = page.locator('[class*="date"], time, [datetime]').first
                if el.count() > 0:
                    record["date"] = (el.text_content(timeout=2000) or "").strip()
            except Exception:
                pass

        if not record["dimensions"]:
            m = DIM_RE.search(body)
            if m:
                record["dimensions"] = m.group(1).strip()

        if not record["file_format"]:
            m = FMT_RE.search(body)
            if m:
                record["file_format"] = m.group(1).upper()

        try:
            crumbs = [
                (el.text_content() or "").strip()
                for el in page.locator('nav[aria-label*="breadcrumb" i] a, [class*="breadcrumb"] a').all()
            ]
            crumbs = [c for c in crumbs if c and c.lower() not in ("home", "rawpixel")]
            if crumbs:
                record["category"] = " > ".join(crumbs)
        except Exception:
            pass

        try:
            col = page.locator('a[href*="/board/"], a[href*="/collection/"], [class*="collection"]').first
            if col.count() > 0:
                record["collection"] = (col.text_content(timeout=1500) or "").strip()
        except Exception:
            pass

        if not record["source_credit"]:
            try:
                src = page.locator('[class*="source"], [class*="credit"], [class*="attribution"]').first
                if src.count() > 0:
                    record["source_credit"] = (src.text_content(timeout=1500) or "").strip()[:300]
            except Exception:
                pass

    except Exception as e:
        print(f"      ⚠️  Error extracting metadata: {e}")
    return record


def fetch_record(page: Page, image_url: str, source_url: str, headless: bool = False) -> dict:
    m = IMAGE_ID_RE.search(image_url)
    image_id = m.group(1) if m else "unknown"
    page.goto(image_url, wait_until="domcontentloaded", timeout=60000)
    wait_for_cloudflare(page, headless=headless)
    page.wait_for_timeout(1500)
    dismiss_cookie_consent(page)
    record = extract_metadata(page, image_url, image_id)
    record["source_url"] = source_url
    try:
        og = page.locator('meta[property="og:image"]').first
        if og.count() > 0:
            record["preview_url"] = og.get_attribute("content") or ""
    except Exception:
        pass
    record["download_url"] = get_download_url(page)
    return record


def get_download_url(page: Page) -> str:
    """Click the page's Download button, capture the file URL the browser is
    sent to, then cancel so nothing is saved."""
    button = page.locator('button:has-text("Download")').first
    if button.count() == 0:
        button = page.locator('a[href*="download"]').first
    if button.count() == 0:
        button = page.locator('[class*="download"]').first
    if button.count() == 0:
        print("      ⚠️  No download button found")
        return ""
    try:
        with page.expect_download(timeout=30000) as dl_info:
            button.click()
        download = dl_info.value
        url = download.url
        download.cancel()
        return url
    except Exception as e:
        print(f"      ⚠️  Could not get download URL: {e}")
        return ""


def upgrade_csv_header(path: Path) -> None:
    """If an existing CSV has older columns, rewrite it with the expanded CSV_FIELDS."""
    if not path.exists() or path.stat().st_size == 0:
        return
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames == CSV_FIELDS:
            return
        rows = list(reader)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in CSV_FIELDS})
    print(f"ℹ️  Upgraded CSV columns in {path} ({len(rows)} existing rows preserved)\n")


def existing_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8") as f:
        return {row["imageId"] for row in csv.DictReader(f) if row.get("imageId")}


def write_log(started: datetime, args, results: dict) -> Path:
    finished = datetime.now()
    log = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    done = results["SUCCESSFUL: WRITTEN"]
    skipped = results["SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT"]
    errors = results["ERRORS"]
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({finished - started})",
             f"Input       : {args.urls}", f"Output      : {args.out}", "", "SUMMARY",
             f"  total: {len(done) + len(skipped) + len(errors)}", f"  done this run: {len(done)}",
             f"  already done (skipped): {len(skipped)}", "  skipped on purpose: 0",
             f"  errors: {len(errors)}"]
    for heading, items in results.items():
        lines += ["", f"{heading} ({len(items)})"]
        for item, detail in items:
            lines += [f"  {item}", f"      {detail}"]
        if not items:
            lines.append("  (none)")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log


def main() -> int:
    ap = argparse.ArgumentParser(description="Export Rawpixel image metadata to CSV.")
    ap.add_argument("--urls", type=Path, default=ROOT / "urls.txt",
                    help="file with one Rawpixel URL per line (default: urls.txt)")
    ap.add_argument("--out", type=Path, default=ROOT / "rawpixel.csv",
                    help="output CSV (default: ./rawpixel.csv; appended to, existing IDs skipped)")
    ap.add_argument("--headless", action="store_true",
                    help="run the browser without a visible window")
    args = ap.parse_args()

    print("=== Rawpixel Metadata Exporter ===\n")

    if not args.urls.exists():
        print(f"❌ {args.urls} not found. Copy urls.txt.example to urls.txt and add URLs.")
        return 1
    urls = read_urls(args.urls)
    if not urls:
        print(f"❌ No URLs in {args.urls}")
        return 1
    print(f"Loaded {len(urls)} URL(s) from {args.urls}\n")

    upgrade_csv_header(args.out)
    seen = existing_ids(args.out)
    new_file = not args.out.exists() or args.out.stat().st_size == 0
    ok = failed = skipped = 0
    started = datetime.now()
    results = {"SUCCESSFUL: WRITTEN": [], "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT": [],
               "ERRORS": [], "WARNINGS": []}

    with sync_playwright() as pw, args.out.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        if new_file:
            writer.writeheader()
            fh.flush()

        context = pw.chromium.launch_persistent_context(
            user_data_dir=ROOT / ".chrome-profile",
            channel="chrome",
            headless=args.headless,
            accept_downloads=True,
        )
        cookies = parse_cookies(SESSION_COOKIE)
        if SESSION_COOKIE and not cookies:
            print("❌ RAWPIXEL_SESSION_COOKIE in .env is not valid. Expected one line:\n"
                  "   RAWPIXEL_SESSION_COOKIE=SSESSxxxx=cookie-value\n"
                  "   (name, '=', value; no quotes or spaces). Fix .env and re-run.")
            context.close()
            return 1
        if not cookies:
            print("⚠️  No session cookie: full-resolution download URLs need a login "
                  "(see README)\n")
        else:
            print(f"Using {len(cookies)} cookie(s): {', '.join(c['name'] for c in cookies)}\n")
            context.add_cookies(cookies)
        page = context.pages[0] if context.pages else context.new_page()

        for u_idx, url in enumerate(urls, 1):
            print(f"\n🔗 [URL {u_idx}/{len(urls)}] {url}")
            try:
                if is_single_image(url):
                    links = [normalize_image_url(url)]
                else:
                    title, links = collect_listing(page, url, headless=args.headless)
                    print(f"✅ {title}: {len(links)} images found")
            except Exception as e:
                print(f"❌ Could not load listing: {e}")
                results["ERRORS"].append((url, f"could not load listing: {e}"))
                failed += 1
                continue

            for i, link in enumerate(links, 1):
                m = IMAGE_ID_RE.search(link)
                if m and m.group(1) in seen:
                    skipped += 1
                    results["SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT"].append((link, "ID already in CSV"))
                    continue
                print(f"   [{i}/{len(links)} | total saved: {ok}] {link}")
                try:
                    record = fetch_record(page, link, url, headless=args.headless)
                    writer.writerow(record)
                    fh.flush()
                    results["SUCCESSFUL: WRITTEN"].append((link, record["title"]))
                    if not record["download_url"]:
                        results["WARNINGS"].append((link, "no download URL captured"))
                    if m:
                        seen.add(m.group(1))
                    ok += 1
                except Exception as e:
                    print(f"      ❌ {e}")
                    results["ERRORS"].append((link, str(e)))
                    failed += 1
                time.sleep(1)

        context.close()

    print(f"\n✅ Done: {ok} rows written, {skipped} already in CSV, {failed} failed")
    print(f"📝 {args.out}")
    print(f"Log: {write_log(started, args, results).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())