#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["html2text", "playwright"]
# ///
"""
fetch_urls_auto.py - save each URL as Markdown; plain HTTP first, headless Chromium when blocked or JS-rendered.

What it does:
- Reads URLs from urls.txt (one per line, # comments ok). Duplicate lines are
  fetched once.
- Tries a plain HTTP fetch first. Falls back to headless Chromium (Playwright)
  when the plain fetch gets 401/403/429 or looks like an empty JS shell / lazy-load
  placeholder page, or when --js is given.
- Detects bot-wall pages ("Just a moment", "Access denied", captcha) and reports
  them as errors instead of saving them as if they were the real page.
- Converts to Markdown with absolute links, a "## Media" image list, and YAML
  front matter (source_url, title, fetched_at, fetch_method).
- Skips URLs whose output file already exists (use --force to redo them), so a
  rerun only does the missing ones.
- Waits a random 4-8 s between pages and retries with exponential backoff.
- Writes results-log-{timestamp}.txt in the current folder every run: summary,
  then lists of written, already-done, skipped-on-purpose, errors, warnings.

First-time setup (downloads the Chromium binary, only needed for the fallback):
    uv run --with playwright playwright install chromium

Usage:
    uv run scripts/web/fetch_urls_auto.py                          # urls.txt -> ./output
    uv run scripts/web/fetch_urls_auto.py urls.txt award-book-list
    uv run scripts/web/fetch_urls_auto.py urls.txt out --js        # always use the browser
    uv run scripts/web/fetch_urls_auto.py urls.txt out --force     # redo existing files
"""

import argparse
import html2text
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

# ---------- Config ----------
MIN_DELAY = 4
MAX_DELAY = 8
MAX_RETRIES = 4
BACKOFF_BASE = 6
PLAIN_TIMEOUT = 20

PAGE_TIMEOUT_MS = 30000
NETWORK_IDLE_TIMEOUT_MS = 6000
SETTLE_TIMEOUT_MS = 1200
SCROLL_PAUSE_MS = 400
MAX_SCROLL_STEPS = 6

# A plain, current desktop Chrome UA. (A custom "...Bot/1.0" suffix gets blocked.)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
PLAIN_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# HTTP codes where a real browser may succeed even though plain HTTP failed.
BROWSER_RETRY_CODES = (401, 403, 429)

RESOLVABLE_ATTRS = {"href", "src", "srcset", "data-src", "data-srcset", "data-lazy-src", "data-original"}
MEDIA_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".avif")

BOT_WALL_PATTERNS = [
    re.compile(r"<title>\s*(just a moment|attention required|access denied|are you a robot)", re.I),
    re.compile(r"cf-browser-verification|cf-challenge|g-recaptcha|h-captcha", re.I),
]


class BlockedError(Exception):
    """Plain HTTP was refused (carries the status code)."""

    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


# ============================================================
# Plain fetch
# ============================================================

def fetch_plain_html(url: str) -> str:
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(url, headers=PLAIN_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=PLAIN_TIMEOUT) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (401, 403):
                raise BlockedError(e.code, f"HTTP {e.code} {e.reason}")  # no point retrying
            if e.code == 429 or 500 <= e.code < 600:
                ra = e.headers.get("Retry-After")
                wait = float(ra) if ra and ra.isdigit() else BACKOFF_BASE * (2 ** (attempt - 1))
                print(f"  HTTP {e.code}. Waiting {wait:.0f}s (attempt {attempt}/{MAX_RETRIES})...")
                time.sleep(wait)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            wait = BACKOFF_BASE * (2 ** (attempt - 1))
            print(f"  Network error: {e}. Waiting {wait:.0f}s (attempt {attempt}/{MAX_RETRIES})...")
            time.sleep(wait)
    if isinstance(last_err, urllib.error.HTTPError) and last_err.code == 429:
        raise BlockedError(429, "HTTP 429 after retries")
    raise RuntimeError(f"Failed after {MAX_RETRIES} attempts: {last_err}")


JS_SHELL_PATTERNS = [
    re.compile(r'<div[^>]+id=["\']root["\'][^>]*>\s*</div>', re.I),
    re.compile(r'<div[^>]+id=["\']app["\'][^>]*>\s*</div>', re.I),
    re.compile(r'<noscript>\s*You need to enable JavaScript', re.I),
]
IMG_TAG_PATTERN = re.compile(r"<img\b[^>]*>", re.I)
SRC_ATTR_PATTERN = re.compile(r'\bsrc\s*=\s*["\']([^"\']*)["\']', re.I)
LAZY_IN_TAG = re.compile(r'\bdata-(?:src|lazy-src|original)\s*=', re.I)


def _tag_has_real_img_src(tag: str) -> bool:
    if LAZY_IN_TAG.search(tag):
        return False
    m = SRC_ATTR_PATTERN.search(tag)
    return bool(m and m.group(1).strip() and not m.group(1).strip().startswith("data:"))


def needs_js_rendering(html: str) -> bool:
    if any(p.search(html) for p in JS_SHELL_PATTERNS):
        return True
    tags = IMG_TAG_PATTERN.findall(html)
    if not tags:
        return False
    return any(LAZY_IN_TAG.search(t) for t in tags) and not any(_tag_has_real_img_src(t) for t in tags)


def looks_like_bot_wall(html: str) -> bool:
    head = html[:6000]
    return any(p.search(head) for p in BOT_WALL_PATTERNS)


# ============================================================
# Browser fetch
# ============================================================

_pw = None  # (playwright, browser, context)


def get_context():
    global _pw
    if _pw is None:
        from playwright.sync_api import sync_playwright
        p = sync_playwright().start()
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            user_agent=USER_AGENT,
            locale="en-US",
            viewport={"width": 1366, "height": 900},
        )
        _pw = (p, browser, context)
        print("  (launching headless browser...)")
    return _pw[2]


def close_browser():
    global _pw
    if _pw is not None:
        p, browser, context = _pw
        try:
            context.close()
            browser.close()
            p.stop()
        finally:
            _pw = None


def auto_scroll(page):
    try:
        page.evaluate(
            """
            async ({stepPause, maxSteps}) => {
                await new Promise((resolve) => {
                    let steps = 0;
                    const step = window.innerHeight;
                    const timer = setInterval(() => {
                        window.scrollBy(0, step);
                        steps += 1;
                        const atBottom = (window.scrollY + window.innerHeight) >= document.body.scrollHeight;
                        if (atBottom || steps >= maxSteps) { clearInterval(timer); resolve(); }
                    }, stepPause);
                });
            }
            """,
            {"stepPause": SCROLL_PAUSE_MS, "maxSteps": MAX_SCROLL_STEPS},
        )
    except Exception as e:
        print(f"  (auto-scroll skipped: {e})")


def fetch_rendered_html(url: str) -> str:
    from playwright.sync_api import TimeoutError as PWTimeout

    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        page = get_context().new_page()
        try:
            resp = page.goto(url, timeout=PAGE_TIMEOUT_MS, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_TIMEOUT_MS)
            except PWTimeout:
                pass
            auto_scroll(page)
            page.wait_for_timeout(SETTLE_TIMEOUT_MS)
            html = page.content()
            status = resp.status if resp else None
            page.close()
            if looks_like_bot_wall(html):
                raise RuntimeError(f"Bot wall / captcha page returned by site (HTTP {status})")
            if status and status >= 400:
                raise RuntimeError(f"Browser got HTTP {status}")
            return html
        except Exception as e:
            last_err = e
            try:
                page.close()
            except Exception:
                pass
            msg = str(e)
            if "Bot wall" in msg or "Browser got HTTP 40" in msg:
                raise  # retrying won't help
            wait = BACKOFF_BASE * (2 ** (attempt - 1))
            print(f"  Error loading page: {e}. Waiting {wait:.0f}s (attempt {attempt}/{MAX_RETRIES})...")
            time.sleep(wait)
    raise RuntimeError(f"Failed after {MAX_RETRIES} attempts: {last_err}")


# ============================================================
# Link resolution, markdown, media
# ============================================================

class LinkResolver(HTMLParser):
    def __init__(self, base_url):
        super().__init__(convert_charrefs=False)
        self.base_url = base_url
        self.out = []

    def _resolve_srcset(self, value):
        parts = []
        for cand in value.split(","):
            bits = cand.strip().split()
            if bits:
                bits[0] = urljoin(self.base_url, bits[0])
                parts.append(" ".join(bits))
        return ", ".join(parts)

    def _emit(self, tag, attrs, closing):
        pieces = [f"<{tag}"]
        for name, value in attrs:
            if value is None:
                pieces.append(f" {name}")
                continue
            if name in RESOLVABLE_ATTRS and value.strip():
                value = self._resolve_srcset(value) if "srcset" in name else urljoin(self.base_url, value)
            pieces.append(f' {name}="{value.replace(chr(34), "&quot;")}"')
        pieces.append(" />" if closing else ">")
        self.out.append("".join(pieces))

    def handle_starttag(self, tag, attrs): self._emit(tag, attrs, False)
    def handle_startendtag(self, tag, attrs): self._emit(tag, attrs, True)
    def handle_endtag(self, tag): self.out.append(f"</{tag}>")
    def handle_data(self, data): self.out.append(data)
    def handle_entityref(self, name): self.out.append(f"&{name};")
    def handle_charref(self, name): self.out.append(f"&#{name};")
    def handle_comment(self, data): self.out.append(f"<!--{data}-->")


def resolve_relative_links(html, base_url):
    r = LinkResolver(base_url)
    r.feed(html)
    r.close()
    return "".join(r.out)


def promote_lazy_attrs(html):
    def repl(m):
        tag = m.group(0)
        lazy = re.search(r'data-(?:src|lazy-src|original)="([^"]+)"', tag)
        if not lazy:
            return tag
        real = lazy.group(1)
        if re.search(r'(?<![a-zA-Z0-9_-])src="[^"]*"', tag):
            return re.sub(r'(?<![a-zA-Z0-9_-])src="[^"]*"', f'src="{real}"', tag, count=1)
        closing = "/>" if tag.endswith("/>") else ">"
        return f'{tag[: -len(closing)]} src="{real}"{closing}'
    return re.sub(r"<img\b[^>]*>", repl, html)


def html_to_markdown(html, base_url):
    html = resolve_relative_links(promote_lazy_attrs(html), base_url)
    conv = html2text.HTML2Text()
    conv.ignore_links = False
    conv.ignore_images = False
    conv.body_width = 0
    return html, conv.handle(html)


def _looks_like_media(url):
    return urlparse(url).path.lower().endswith(MEDIA_EXTENSIONS)


class MediaExtractor(HTMLParser):
    def __init__(self, page_url):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.links = []
        self.media = []

    def _ctx(self):
        for h in reversed(self.links):
            if h:
                return h
        return self.page_url

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a":
            self.links.append(a.get("href", ""))
        if tag in ("img", "source"):
            if a.get("src") and _looks_like_media(a["src"]):
                self.media.append((a["src"], self._ctx()))
            for cand in (a.get("srcset") or "").split(","):
                u = cand.strip().split()[0] if cand.strip() else ""
                if u and _looks_like_media(u):
                    self.media.append((u, self._ctx()))

    def handle_startendtag(self, tag, attrs): self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "a" and self.links:
            self.links.pop()


def make_media_section(html, page_url):
    ex = MediaExtractor(page_url)
    ex.feed(html)
    ex.close()
    seen, lines = set(), ["## Media\n"]
    for url, ctx in ex.media:
        if url not in seen:
            seen.add(url)
            lines.append(f"![{ctx}]({url})")
    return "\n".join(lines) + "\n\n" if len(lines) > 1 else ""


SECTION_MARKERS = [
    (re.compile(r"^##\s*More from (?:@\S+|\[@[^\]]+\]\([^)]*\))\s*$", re.I | re.M), "## More from this blog"),
    (re.compile(r"^Check these out\s*$", re.I | re.M), "## Other blogs you might like"),
    (re.compile(r"^#{1,2}\s*(?:#\s*)?More like this\s*$", re.I | re.M), "## More like this (other blogs)"),
]


def label_sections(md):
    body = "## Main post\n\n" + md
    for pat, rep in SECTION_MARKERS:
        body = pat.sub(rep, body)
    return body


# ============================================================
# Files, front matter
# ============================================================

def slugify_from_url(url):
    p = urlparse(url)
    host = p.netloc.replace("www.", "")
    path = p.path.strip("/")
    base = f"{host}-{path}" if path else host
    base = re.sub(r"[\/]+", "-", base)
    base = re.sub(r"[^a-zA-Z0-9\-_.]+", "-", base)
    return (re.sub(r"-{2,}", "-", base).strip("-") or "page")[:150]


def extract_title(html):
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def make_front_matter(url, title, method):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        "---\n"
        f'source_url: "{url}"\n'
        f'title: "{title.replace(chr(34), chr(39))}"\n'
        f"fetched_at: {ts}\n"
        f"fetch_method: {method}\n"
        "---\n\n"
    )


def fetch_and_process(url, force_js):
    """Returns (title, method, media_section, body, notes)."""
    notes = []
    html, method = None, "plain"
    if not force_js:
        try:
            html = fetch_plain_html(url)
        except BlockedError as e:
            print(f"  Plain fetch blocked ({e}) - trying headless browser...")
            notes.append(f"plain fetch blocked ({e}); used browser")
        else:
            if looks_like_bot_wall(html):
                print("  Plain fetch returned a bot-wall page - trying headless browser...")
                notes.append("plain fetch returned bot-wall page; used browser")
                html = None
            elif needs_js_rendering(html):
                print("  Plain fetch looks JS-rendered - using headless browser...")
                notes.append("page looked JS-rendered; used browser")
                html = None
    if html is None:
        html = fetch_rendered_html(url)
        method = "browser"
    title = extract_title(html)
    resolved, md = html_to_markdown(html, url)
    return title, method, make_media_section(resolved, url), label_sections(md), notes


# ============================================================
# Results log
# ============================================================

def write_log(path, started, finished, input_path, output_dir, total, written, already, skipped, errors, warnings):
    def block(title, items):
        out = [f"{title} ({len(items)})"]
        if not items:
            out.append("  (none)")
        for item, detail in items:
            out.append(f"  {item}")
            if detail:
                out.append(f"      {detail}")
        return out

    fmt = "%Y-%m-%d %H:%M:%S"
    lines = [
        f"Run started : {started.strftime(fmt)}",
        f"Run finished: {finished.strftime(fmt)} (duration {str(finished - started).split('.')[0]})",
        f"Input       : {input_path}",
        f"Output      : {output_dir}",
        "",
        "SUMMARY",
        f"  Total URLs in input           : {total}",
        f"  Done this run                 : {len(written)}",
        f"  Already done (skipped)        : {len(already)}",
        f"  Skipped on purpose (duplicate): {len(skipped)}",
        f"  Errors                        : {len(errors)}",
        "",
    ]
    for title, items in [
        ("SUCCESSFUL: WRITTEN", written),
        ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already),
        ("SKIPPED ON PURPOSE: DUPLICATE URL IN INPUT", skipped),
        ("ERRORS", errors),
        ("WARNINGS", warnings),
    ]:
        lines += block(title, items) + [""]
    Path(path).write_text("\n".join(lines), encoding="utf-8")


# ============================================================
# Main
# ============================================================

def main():
    ap = argparse.ArgumentParser(description="Fetch URLs to Markdown (plain HTTP, browser fallback).")
    ap.add_argument("urls_file", nargs="?", default="urls.txt")
    ap.add_argument("output_dir", nargs="?", default="output")
    ap.add_argument("--js", action="store_true", help="always use the headless browser")
    ap.add_argument("--force", action="store_true", help="redo URLs whose output file already exists")
    args = ap.parse_args()

    started = datetime.now()
    log_path = f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt"

    if not os.path.exists(args.urls_file):
        print(f"Error: {args.urls_file} not found.")
        sys.exit(1)
    os.makedirs(args.output_dir, exist_ok=True)

    with open(args.urls_file, encoding="utf-8") as f:
        lines = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]

    written, already, skipped, errors, warnings = [], [], [], [], []
    seen = set()
    todo = []
    for url in lines:
        if url in seen:
            skipped.append((url, "duplicate of an earlier line in the input"))
        else:
            seen.add(url)
            todo.append(url)

    print(f"{len(lines)} line(s), {len(todo)} unique URL(s). Saving to '{args.output_dir}/'.\n")

    try:
        pending_delay = False
        for i, url in enumerate(todo, start=1):
            filepath = os.path.join(args.output_dir, slugify_from_url(url) + ".md")
            if os.path.exists(filepath) and not args.force:
                print(f"[{i}/{len(todo)}] Already saved, skipping: {url}")
                already.append((url, filepath))
                continue

            if pending_delay:
                time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))
            pending_delay = True

            print(f"[{i}/{len(todo)}] Fetching: {url}")
            try:
                title, method, media, body, notes = fetch_and_process(url, args.js)
                with open(filepath, "w", encoding="utf-8") as out:
                    out.write(make_front_matter(url, title, method) + media + body)
            except Exception as e:  # one failure never stops the run
                print(f"  FAILED: {e}\n")
                errors.append((url, str(e)))
                continue
            print(f"  Saved ({method}) -> {filepath}\n")
            written.append((url, f"{filepath} [{method}]"))
            for n in notes:
                warnings.append((url, n))
    finally:
        close_browser()
        finished = datetime.now()
        write_log(log_path, started, finished, args.urls_file, args.output_dir,
                  len(lines), written, already, skipped, errors, warnings)

    print(f"Done. {len(written)} written, {len(already)} already done, {len(skipped)} duplicates, {len(errors)} errors.")
    print(f"Results log: {log_path}")


if __name__ == "__main__":
    main()
