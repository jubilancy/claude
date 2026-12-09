#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright", "beautifulsoup4", "lxml"]
# ///
"""
site_export.py - Mirror a published website (Cargo, Framer, Webflow, Wix...) into an offline, static ZIP.

What it does:
- Opens each page in a real headless Chromium (Playwright), so JavaScript-built sites
  (Cargo, Framer, Wix, Notion sites) are captured as the visitor sees them, not as an empty shell.
- Crawls every same-site page: follows <a> links and also seeds from /sitemap.xml.
- Scrolls each page to trigger lazy-loaded images, then saves every file the browser loaded
  (images, fonts, CSS, video) and fetches anything referenced but not loaded (srcset variants,
  favicons, CSS url()/@import, <video>/<source>).
- Rewrites every URL in HTML, inline styles, <style> blocks and CSS files to relative paths, so the
  copy opens straight from disk (file://) or any static host. External CDN files are stored under
  _external/<host>/.
- Captures web-component sites (open shadow roots, e.g. Cargo 3 galleries) as declarative shadow DOM, and
  finds links inside shadow roots.
- Strips scripts by default (the saved page is the final rendered DOM, so scripts would only
  re-run against dead APIs); --keep-scripts leaves them in. Removes integrity/<base> attributes,
  which break a copy. Blocks common analytics/tracker hosts (--keep-trackers to allow).
- Verifies the finished copy: every relative reference must exist on disk; unlocalized
  asset URLs and unmapped internal links are reported as warnings.
- --offline packages whatever a stopped run already saved, without touching the network.
- Resumable: pages and assets already in the output are skipped (--force to redo). State lives in
  <output>/.mirror-state/ and is left out of the ZIP.
- Retries on 429/503, limits concurrency, polite --delay between pages.
- Writes results-log-{timestamp}.txt in the current folder every run (written, skipped,
  errors, warnings) and prints its path.

Only mirror sites you own or have permission to copy.

Usage:
    uv run scripts/web/site_export.py https://example.cargo.site
    uv run scripts/web/site_export.py https://example.cargo.site --output my-site
    uv run scripts/web/site_export.py https://example.cargo.site --max-pages 50 --depth 3
    uv run scripts/web/site_export.py https://example.cargo.site --keep-scripts
    uv run scripts/web/site_export.py https://example.cargo.site --no-zip --force
    uv run scripts/web/site_export.py https://example.cargo.site -o my-site --offline   # package a stopped run, no network
    uv run python -m http.server -d my-site 8000      # preview the copy
"""

import argparse
import asyncio
import hashlib
import json
import mimetypes
import os
import posixpath
import re
import shutil
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote, urldefrag, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

STATE_DIR = ".mirror-state"
TRACKER_RE = re.compile(
    r"https?://([^/]*\.)?(google-analytics\.com|googletagmanager\.com|doubleclick\.net|"
    r"facebook\.net|hotjar\.com|plausible\.io|segment\.io|clarity\.ms)/", re.I)
NON_PAGE_EXTS = {
    ".pdf", ".zip", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".ico", ".mp4", ".webm",
    ".mov", ".mp3", ".wav", ".woff", ".woff2", ".ttf", ".otf", ".css", ".js", ".json", ".xml", ".txt",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".epub",
}
LINK_RELS_KEEP = {"stylesheet", "icon", "shortcut", "apple-touch-icon", "mask-icon", "preload", "manifest"}
URL_ATTRS = ("src", "poster", "data-src", "data-original", "data-lazy-src", "data-poster")
SRCSET_ATTRS = ("srcset", "data-srcset")
CSS_URL_RE = re.compile(r"""url\(\s*(['"]?)(.*?)\1\s*\)""", re.I)
CSS_IMPORT_RE = re.compile(r"""@import\s+(['"])(.*?)\1""", re.I)
SKIP_PREFIXES = ("data:", "#", "mailto:", "tel:", "javascript:", "blob:", "about:")

SCROLL_JS = """async () => {
  await new Promise(res => {
    let y = 0; const step = 600;
    const t = setInterval(() => {
      window.scrollBy(0, step); y += step;
      if (y >= document.documentElement.scrollHeight + step) { clearInterval(t); window.scrollTo(0, 0); res(); }
    }, 120);
    setTimeout(() => { clearInterval(t); res(); }, 25000);
  });
}"""

# page.content() drops open shadow roots, so web-component sites (Cargo 3 galleries) lose their content.
# This writes each shadow root back into the DOM as a <template shadowrootmode="open"> (declarative shadow DOM),
# deepest hosts first, so the saved page shows it without any JavaScript.
FLATTEN_SHADOW_JS = """() => {
  const hosts = [];
  (function walk(root) {
    root.querySelectorAll('*').forEach(el => {
      if (el.shadowRoot) { walk(el.shadowRoot); hosts.push(el); }
    });
  })(document);
  hosts.forEach(el => {
    const sr = el.shadowRoot;
    const t = document.createElement('template');
    t.setAttribute('shadowrootmode', sr.mode);
    let css = '';
    for (const sheet of sr.adoptedStyleSheets || []) {
      try { css += [...sheet.cssRules].map(r => r.cssText).join('\\n'); } catch (e) {}
    }
    t.innerHTML = (css ? '<style>' + css + '</style>' : '') + sr.innerHTML;
    el.prepend(t);
  });
  return hosts.length;
}"""
LINKS_JS = """() => {
  const out = [];
  (function walk(root) {
    root.querySelectorAll('a[href]').forEach(a => out.push(a.href));
    root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) walk(el.shadowRoot); });
  })(document);
  return out;
}"""


# --------------------------------------------------------------------------
# URL / path helpers
# --------------------------------------------------------------------------

def norm_host(host: str) -> str:
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def clean_url(url: str) -> str:
    url, _ = urldefrag(url)
    p = urlparse(url)
    return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path or "/", p.params, p.query, ""))


def safe_segments(path: str) -> list[str]:
    segs = []
    for s in unquote(path).split("/"):
        if s in ("", ".", ".."):
            continue
        s = re.sub(r'[<>:"|?*\\\x00-\x1f]', "_", s)
        if len(s) > 100:
            stem, ext = os.path.splitext(s)
            s = stem[:80] + "-" + hashlib.md5(s.encode()).hexdigest()[:6] + ext
        segs.append(s)
    return segs


def rel_link(from_rel: str, to_rel: str) -> str:
    start = posixpath.dirname(from_rel) or "."
    return quote(posixpath.relpath(to_rel, start), safe="/%@:+,;=~")


def parse_srcset(value: str) -> list[tuple[str, str]]:
    out = []
    for part in re.split(r",\s+(?=\S)", value.strip()):
        bits = part.strip().split()
        if bits:
            out.append((bits[0], " ".join(bits[1:])))
    return out


# --------------------------------------------------------------------------
# Mirror
# --------------------------------------------------------------------------

class Mirror:
    def __init__(self, args):
        self.args = args
        self.start = clean_url(args.url)
        self.site_host = norm_host(urlparse(self.start).netloc)
        self.out = Path(args.output).resolve()
        self.state_dir = self.out / STATE_DIR
        self.state_file = self.state_dir / "state.json"
        self.pages: dict[str, dict] = {}      # url -> {"rel": str, "links": [str]}
        self.assets: dict[str, str] = {}      # url -> rel path
        self.asset_types: dict[str, str] = {}
        self.failed: dict[str, str] = {}
        self.seen: set[str] = set()
        # log buckets
        self.written: list[tuple[str, str]] = []
        self.skipped_exists: list[str] = []
        self.skipped_purpose: list[tuple[str, str]] = []
        self.errors: list[tuple[str, str]] = []
        self.warnings: list[tuple[str, str]] = []
        self.unmapped: dict[str, set] = {}   # page url -> internal links left absolute (not crawled)
        self.ctx = None
        self.asset_sem = asyncio.Semaphore(4)

    # ---- state ----
    def load_state(self):
        if self.args.force or not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return
        self.pages = {u: p for u, p in data.get("pages", {}).items() if (self.state_dir / "raw" / p["rel"]).exists()}
        self.assets = {u: r for u, r in data.get("assets", {}).items() if (self.out / r).exists()}
        self.asset_types = data.get("asset_types", {})

    def save_state(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(
            {"pages": self.pages, "assets": self.assets, "asset_types": self.asset_types}), encoding="utf-8")

    # ---- paths ----
    def is_site(self, url: str) -> bool:
        return norm_host(urlparse(url).netloc) == self.site_host

    def local_rel(self, url: str, is_page: bool, ctype: str = "") -> str:
        p = urlparse(url)
        segs = safe_segments(p.path)
        if is_page:
            if segs and segs[-1].lower().endswith((".html", ".htm")):
                rel = "/".join(segs)
            else:
                rel = "/".join(segs + ["index.html"])
        else:
            if not segs:
                segs = ["index"]
            if "." not in segs[-1] and ctype:
                ext = mimetypes.guess_extension(ctype.split(";")[0].strip()) or ""
                segs[-1] += {".jpe": ".jpg"}.get(ext, ext)
            rel = "/".join(segs)
        if p.query:
            stem, ext = posixpath.splitext(rel)
            rel = f"{stem}-{hashlib.md5(p.query.encode()).hexdigest()[:8]}{ext}"
        if not self.is_site(url):
            rel = f"_external/{p.netloc.lower().replace(':', '_')}/{rel}"
        return rel

    # ---- assets ----
    def save_asset(self, url: str, body: bytes, ctype: str):
        if url in self.assets:
            return
        rel = self.local_rel(url, False, ctype)
        dest = self.out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        self.assets[url] = rel
        self.asset_types[url] = ctype
        if "css" in ctype or rel.lower().endswith(".css"):
            orig = self.state_dir / "css" / rel
            orig.parent.mkdir(parents=True, exist_ok=True)
            orig.write_bytes(body)
        self.written.append((f"[asset] {url}", rel))

    async def fetch_asset(self, url: str, referer: str = ""):
        if url in self.assets or url in self.failed or TRACKER_RE.match(url):
            return
        if not url.startswith(("http://", "https://")):
            return
        async with self.asset_sem:
            for attempt in range(4):
                try:
                    r = await self.ctx.request.get(
                        url, headers={"Referer": self.start}, timeout=60000)
                    if r.status == 200:
                        body = await r.body()
                        if len(body) > self.args.max_asset_mb * 1024 * 1024:
                            self.skipped_purpose.append((url, f"larger than --max-asset-mb ({len(body) // 1048576} MB)"))
                            self.failed[url] = "too large"
                            return
                        self.save_asset(url, body, r.headers.get("content-type", ""))
                        return
                    if r.status in (429, 503) and attempt < 3:
                        await asyncio.sleep(5 * 2 ** attempt)
                        continue
                    self.failed[url] = f"HTTP {r.status}"
                    self.errors.append((f"[asset] {url}", f"HTTP {r.status}"))
                    return
                except Exception as e:  # noqa: BLE001
                    if attempt == 3:
                        self.failed[url] = repr(e)
                        self.errors.append((f"[asset] {url}", repr(e)))
                        return
                    await asyncio.sleep(2)

    # ---- crawl ----
    async def render_page(self, page, url: str):
        pending = []

        async def on_response(resp):
            try:
                rtype = resp.request.resource_type
                if rtype == "document" or resp.status != 200:
                    return
                if rtype in ("xhr", "fetch") and not self.args.keep_scripts:
                    return
                u = clean_url(resp.url)
                if u in self.assets or not u.startswith("http"):
                    return
                self.save_asset(u, await resp.body(), resp.headers.get("content-type", ""))
            except Exception:  # noqa: BLE001 - body unavailable (redirect, aborted): fetched later if referenced
                pass

        page.on("response", lambda r: pending.append(asyncio.ensure_future(on_response(r))))
        resp = await page.goto(url, wait_until="load", timeout=60000)
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:  # noqa: BLE001
            pass
        await page.evaluate(SCROLL_JS)
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        links = await page.evaluate(LINKS_JS)
        if not self.args.keep_scripts:
            await page.evaluate(FLATTEN_SHADOW_JS)
        html = await page.content()
        final = clean_url(page.url)
        await asyncio.gather(*pending, return_exceptions=True)
        return resp, html, links, final

    async def process_page(self, page, url: str, depth: int, queue: asyncio.Queue):
        if url in self.pages:
            self.skipped_exists.append(url)
            links = self.pages[url]["links"]
        else:
            last_err = None
            for attempt in range(3):
                try:
                    resp, html, links, final = await self.render_page(page, url)
                    break
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    await asyncio.sleep(3 * (attempt + 1))
            else:
                self.errors.append((url, f"render failed: {last_err!r}"))
                return
            if resp is not None and resp.status >= 400:
                self.errors.append((url, f"HTTP {resp.status}"))
                return
            rel = self.local_rel(final, True)
            raw = self.state_dir / "raw" / rel
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_text(html, encoding="utf-8")
            links = sorted({clean_url(l) for l in links if l.startswith(("http://", "https://"))})
            self.pages[url] = {"rel": rel, "links": links}
            if final != url:
                self.pages[final] = {"rel": rel, "links": links}
                self.seen.add(final)
            self.written.append((url, f"{rel}  ({len(links)} links)"))
            self.save_state()
            await asyncio.sleep(self.args.delay)
        if depth >= self.args.depth:
            return
        for l in links:
            await self.enqueue(l, depth + 1, queue)

    async def enqueue(self, url: str, depth: int, queue: asyncio.Queue):
        if url in self.seen or not self.is_site(url):
            return
        self.seen.add(url)
        ext = posixpath.splitext(urlparse(url).path)[1].lower()
        if ext in NON_PAGE_EXTS:
            await self.fetch_asset(url, self.start)
            return
        if len(self.seen_pages) >= self.args.max_pages:
            self.skipped_purpose.append((url, f"beyond --max-pages ({self.args.max_pages})"))
            return
        self.seen_pages.add(url)
        queue.put_nowait((url, depth))

    async def sitemap_urls(self) -> list[str]:
        found, todo, done = [], [urljoin(self.start, "/sitemap.xml")], set()
        while todo and len(done) < 20:
            sm = todo.pop()
            done.add(sm)
            try:
                r = await self.ctx.request.get(sm, timeout=30000)
                if r.status != 200:
                    continue
                text = await r.text()
            except Exception:  # noqa: BLE001
                continue
            for loc in re.findall(r"<loc>\s*(.*?)\s*</loc>", text, re.S):
                loc = loc.replace("&amp;", "&")
                (todo if loc.lower().endswith(".xml") else found).append(loc)
        return [clean_url(u) for u in found if self.is_site(u)]

    async def crawl(self, browser):
        self.ctx = await browser.new_context(viewport={"width": 1440, "height": 900})
        await self.ctx.route(TRACKER_RE, lambda route: route.abort()) if not self.args.keep_trackers else None
        queue: asyncio.Queue = asyncio.Queue()
        self.seen_pages: set[str] = set()
        await self.enqueue(self.start, 0, queue)
        for u in await self.sitemap_urls():
            await self.enqueue(u, 1, queue)

        async def worker():
            while True:
                url, depth = await queue.get()
                page = None
                try:
                    # a fresh page per URL: listeners and cached response bodies are freed when it closes
                    page = await self.ctx.new_page()
                    await self.process_page(page, url, depth, queue)
                except Exception as e:  # noqa: BLE001
                    self.errors.append((url, repr(e)))
                finally:
                    if page is not None:
                        try:
                            await page.close()
                        except Exception:  # noqa: BLE001
                            pass
                    queue.task_done()

        workers = [asyncio.create_task(worker()) for _ in range(self.args.concurrency)]
        await queue.join()
        for w in workers:
            w.cancel()

    # ---- html refs ----
    def html_refs(self, soup):
        """Yield (tag, attr, kind) for every URL-bearing attribute. kind: url | link | srcset | style."""
        for tag in soup.find_all(True):
            for a in URL_ATTRS:
                if tag.has_attr(a):
                    yield tag, a, "url"
            if tag.name == "link" and tag.has_attr("href"):
                rels = {r.lower() for r in (tag.get("rel") or [])}
                if rels & LINK_RELS_KEEP:
                    yield tag, "href", "url"
            elif tag.name == "a" and tag.has_attr("href"):
                yield tag, "href", "link"
            for a in SRCSET_ATTRS:
                if tag.has_attr(a):
                    yield tag, a, "srcset"
            if tag.has_attr("style"):
                yield tag, "style", "style"

    def css_urls(self, css: str, base: str) -> list[str]:
        refs = [m.group(2) for m in CSS_URL_RE.finditer(css)] + [m.group(2) for m in CSS_IMPORT_RE.finditer(css)]
        return [clean_url(urljoin(base, r.strip())) for r in refs if r.strip() and not r.strip().startswith(SKIP_PREFIXES)]

    async def collect_missing_assets(self):
        for url, info in list(self.pages.items()):
            raw = (self.state_dir / "raw" / info["rel"]).read_text(encoding="utf-8")
            soup = BeautifulSoup(raw, "lxml")
            wanted = []
            for tag, attr, kind in self.html_refs(soup):
                val = tag[attr]
                if kind == "url":
                    wanted.append(val)
                elif kind == "srcset":
                    wanted += [u for u, _ in parse_srcset(val)]
                elif kind == "style":
                    wanted += [m.group(2) for m in CSS_URL_RE.finditer(val)]
                elif kind == "link" and self.is_site(urljoin(url, val)):
                    ext = posixpath.splitext(urlparse(val).path)[1].lower()
                    if ext in NON_PAGE_EXTS:
                        wanted.append(val)
            for st in soup.find_all("style"):
                wanted += [m.group(2) for m in CSS_URL_RE.finditer(st.get_text())]
            urls = {clean_url(urljoin(url, w.strip())) for w in wanted
                    if w.strip() and not w.strip().startswith(SKIP_PREFIXES)}
            await asyncio.gather(*(self.fetch_asset(u, url) for u in urls))

    async def collect_css_assets(self):
        for _ in range(5):  # CSS can @import CSS that references fonts/images
            before = len(self.assets)
            for url, rel in list(self.assets.items()):
                if not ("css" in self.asset_types.get(url, "") or rel.lower().endswith(".css")):
                    continue
                orig = self.state_dir / "css" / rel
                if orig.exists():
                    css = orig.read_text(encoding="utf-8", errors="replace")
                    await asyncio.gather(*(self.fetch_asset(u, url) for u in self.css_urls(css, url)))
            if len(self.assets) == before:
                break

    # ---- rewrite ----
    def rewrite_css(self, css: str, base: str, from_rel: str) -> str:
        def sub_url(m):
            ref = m.group(2).strip()
            if not ref or ref.startswith(SKIP_PREFIXES):
                return m.group(0)
            target = self.assets.get(clean_url(urljoin(base, ref)))
            if not target:
                return m.group(0)
            frag = urlparse(ref).fragment
            return f"url('{rel_link(from_rel, target)}{'#' + frag if frag else ''}')"

        def sub_import(m):
            target = self.assets.get(clean_url(urljoin(base, m.group(2).strip())))
            return f"@import '{rel_link(from_rel, target)}'" if target else m.group(0)

        return CSS_IMPORT_RE.sub(sub_import, CSS_URL_RE.sub(sub_url, css))

    def map_ref(self, value: str, base: str, from_rel: str, kind: str, page_url: str):
        v = value.strip()
        if not v or v.startswith(SKIP_PREFIXES):
            return value
        absu = clean_url(urljoin(base, v))
        frag = urlparse(urljoin(base, v)).fragment
        target = None
        if kind == "link":
            if absu in self.pages:
                target = self.pages[absu]["rel"]
            elif absu in self.assets:
                target = self.assets[absu]
            elif self.is_site(absu):
                self.unmapped.setdefault(page_url, set()).add(absu)
        else:
            target = self.assets.get(absu)
        if not target:
            return value if kind != "link" else absu
        return rel_link(from_rel, target) + (f"#{frag}" if frag else "")

    def rewrite_pages(self):
        done = set()
        for url, info in self.pages.items():
            rel = info["rel"]
            if rel in done:
                continue
            done.add(rel)
            raw = (self.state_dir / "raw" / rel).read_text(encoding="utf-8")
            soup = BeautifulSoup(raw, "lxml")
            if not self.args.keep_scripts:
                for s in soup.find_all("script"):
                    if (s.get("type") or "").lower() != "application/ld+json":
                        s.decompose()
                for l in soup.find_all("link", rel=lambda r: r and "modulepreload" in r):
                    l.decompose()
            for b in soup.find_all("base"):
                b.decompose()
            for tag in soup.find_all(True):
                for a in ("integrity", "crossorigin", "nonce"):
                    if tag.has_attr(a):
                        del tag[a]
            for tag, attr, kind in list(self.html_refs(soup)):
                val = tag[attr]
                if kind == "srcset":
                    parts = [(self.map_ref(u, url, rel, "url", url), d) for u, d in parse_srcset(val)]
                    tag[attr] = ", ".join(f"{u} {d}".strip() for u, d in parts)
                elif kind == "style":
                    tag[attr] = self.rewrite_css(val, url, rel)
                else:
                    tag[attr] = self.map_ref(val, url, rel, kind, url)
            for st in soup.find_all("style"):
                if st.string or st.get_text():
                    st.string = self.rewrite_css(st.get_text(), url, rel)
            dest = self.out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(soup), encoding="utf-8")
        # CSS files, from their saved originals
        for url, rel in self.assets.items():
            orig = self.state_dir / "css" / rel
            if orig.exists():
                css = orig.read_text(encoding="utf-8", errors="replace")
                (self.out / rel).write_text(self.rewrite_css(css, url, rel), encoding="utf-8")

    def summarize_unmapped(self):
        for page_url, links in self.unmapped.items():
            sample = ", ".join(sorted(links)[:3])
            self.warnings.append((page_url, f"{len(links)} internal links not mirrored (over --max-pages/--depth), left absolute, e.g. {sample}"))

    def verify(self):
        """Every relative reference in the output must exist; absolute asset URLs mean something was not localized."""
        for url, info in self.pages.items():
            rel = info["rel"]
            soup = BeautifulSoup((self.out / rel).read_text(encoding="utf-8"), "lxml")
            for tag, attr, kind in self.html_refs(soup):
                if kind in ("srcset", "style"):
                    continue
                v = tag[attr].strip()
                if not v or v.startswith(SKIP_PREFIXES):
                    continue
                if v.startswith(("http://", "https://")):
                    if kind == "url" and not TRACKER_RE.match(v):
                        self.warnings.append((rel, f"asset not localized: {v}"))
                    continue
                path = unquote(urlparse(v).path)
                if path and not (self.out / posixpath.normpath(posixpath.join(posixpath.dirname(rel), path))).exists():
                    self.warnings.append((rel, f"broken relative reference: {v}"))

    def make_zip(self) -> Path:
        zip_path = self.out.with_suffix(".zip") if self.out.suffix == "" else Path(str(self.out) + ".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(self.out.rglob("*")):
                if f.is_file() and STATE_DIR not in f.relative_to(self.out).parts:
                    z.write(f, f.relative_to(self.out).as_posix())
        return zip_path


# --------------------------------------------------------------------------
# Results log
# --------------------------------------------------------------------------

def write_results_log(path: Path, meta: dict, m: Mirror):
    n_asset = sum(1 for u, _ in m.written if u.startswith("[asset]"))
    n_page = len(m.written) - n_asset
    L = [
        "site_export results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']}  (duration {meta['duration']})",
        f"Input       : {meta['input']}",
        f"Output      : {meta['output']}" + (f"   ZIP: {meta['zip']}" if meta.get("zip") else ""),
        "",
        "SUMMARY",
        f"  Total pages found                     : {len(m.pages) + len([1 for u, _ in m.skipped_purpose if 'max-pages' in _]) + len([1 for u, e in m.errors if not u.startswith('[asset]')])}",
        f"  Done this run (pages / assets)        : {n_page} / {n_asset}",
        f"  Already done (skipped)                : {len(m.skipped_exists)}",
        f"  Skipped on purpose                    : {len(m.skipped_purpose)}",
        f"  Errors                                : {len(m.errors)}",
        f"  Warnings                              : {len(m.warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(m.written)})",
    ]
    L += [f"  {u}\n    -> {d}" for u, d in m.written] or ["  (none)"]
    L += ["", f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(m.skipped_exists)})"]
    L += [f"  {u}" for u in m.skipped_exists] or ["  (none)"]
    L += ["", f"SKIPPED ON PURPOSE: OVER A LIMIT ({len(m.skipped_purpose)})"]
    L += [f"  {u}\n    {w}" for u, w in m.skipped_purpose] or ["  (none)"]
    L += ["", f"ERRORS ({len(m.errors)})"]
    L += [f"  {u}\n    {e}" for u, e in m.errors] or ["  (none)"]
    L += ["", f"WARNINGS ({len(m.warnings)})"]
    L += [f"  {u}\n    {w}" for u, w in m.warnings] or ["  (none)"]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

async def run(args, m: Mirror):
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(executable_path=args.chrome_path or None, args=["--no-sandbox"])
        except Exception:  # noqa: BLE001 - pinned Playwright build not installed: use the system Chromium
            fallback = args.chrome_path or "/opt/pw-browsers/chromium"
            browser = await pw.chromium.launch(executable_path=fallback, args=["--no-sandbox"])
        try:
            m.load_state()
            await m.crawl(browser)
            await m.collect_missing_assets()
            await m.collect_css_assets()
            m.save_state()
        finally:
            await browser.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Mirror a published website into an offline static copy.")
    ap.add_argument("url")
    ap.add_argument("--output", "-o", help="output folder (default: derived from the host name)")
    ap.add_argument("--max-pages", type=int, default=500)
    ap.add_argument("--depth", type=int, default=10, help="link depth from the start page")
    ap.add_argument("--concurrency", type=int, default=3, help="pages rendered in parallel")
    ap.add_argument("--delay", type=float, default=0.5, help="seconds to pause after each page")
    ap.add_argument("--max-asset-mb", type=int, default=200)
    ap.add_argument("--keep-scripts", action="store_true", help="keep <script> tags and XHR responses")
    ap.add_argument("--keep-trackers", action="store_true", help="do not block analytics/tracker hosts")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--force", action="store_true", help="redo pages/assets already in the output")
    ap.add_argument("--offline", action="store_true",
                    help="no network: rewrite, verify and ZIP what is already saved in the output folder")
    ap.add_argument("--chrome-path", help="path to a Chromium executable")
    args = ap.parse_args()
    if "://" not in args.url:
        args.url = "https://" + args.url
    args.output = args.output or re.sub(r"[^A-Za-z0-9._-]", "_", urlparse(args.url).netloc)

    started = datetime.now()
    t0 = time.time()
    m = Mirror(args)
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    zip_path = None
    try:
        if args.force and m.out.exists():
            shutil.rmtree(m.out)
        m.out.mkdir(parents=True, exist_ok=True)
        if args.offline:
            m.load_state()
        else:
            asyncio.run(run(args, m))
        m.rewrite_pages()
        m.summarize_unmapped()
        m.verify()
        if not args.no_zip:
            zip_path = m.make_zip()
    except KeyboardInterrupt:
        m.errors.append((args.url, "run interrupted"))
    except Exception as e:  # noqa: BLE001 - the log is written even when everything fails
        m.errors.append((args.url, f"run failed: {e!r}"))
    finished = datetime.now()
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "finished": finished.strftime("%Y-%m-%d %H:%M:%S"),
            "duration": f"{time.time() - t0:.0f}s", "input": args.url, "output": str(m.out),
            "zip": str(zip_path) if zip_path else ""}
    write_results_log(log_path, meta, m)
    print(f"Pages: {len(m.pages)}  Assets: {len(m.assets)}  Errors: {len(m.errors)}  Warnings: {len(m.warnings)}")
    if zip_path:
        print(f"ZIP: {zip_path}")
    print(f"Results log: {log_path.resolve()}")
    return 1 if m.errors and not m.pages else 0


if __name__ == "__main__":
    sys.exit(main())
