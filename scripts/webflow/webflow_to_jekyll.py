#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["beautifulsoup4", "pyyaml"]
# ///
"""
webflow_to_jekyll.py - turn a Webflow site (export zip or live link) into a Jekyll theme.

What it does:
- Reads a Webflow code export (.zip or unpacked folder), or crawls a published
  Webflow site starting from its link.
- Splits the design into _layouts/ (default, page, post) and _includes/ (head,
  header, footer, scripts), and writes each Webflow page as a Jekyll page.
- Turns every filled CMS list into an editable _data/<name>.yml file plus a loop
  in the page. On a live site, CMS item pages become a Jekyll collection.
- Downloads images, fonts, CSS and JavaScript into assets/ and rewrites the links,
  so the theme no longer needs Webflow's servers. Works under a GitHub Pages
  project address (baseurl) too.
- Writes _config.yml, Gemfile, a gemspec and a README into the theme.
- Writes results-log-{timestamp}.txt in the current folder every run, listing
  pages, assets, skipped items, errors, and warnings for what needs attention.

A code export has no CMS content (Webflow leaves it out), so use the live link
for sites built on CMS lists. Webflow forms and site search need Webflow's own
hosting; the log names each page that has one.

Usage:
    uv run scripts/webflow/webflow_to_jekyll.py my-site.webflow.zip             # writes ./my-site-jekyll/
    uv run scripts/webflow/webflow_to_jekyll.py https://my-site.webflow.io/     # read the published site
    uv run scripts/webflow/webflow_to_jekyll.py my-site.webflow.zip --out theme --name my-theme
    uv run scripts/webflow/webflow_to_jekyll.py https://my-site.webflow.io/ --zip        # also write a .zip
    uv run scripts/webflow/webflow_to_jekyll.py https://my-site.webflow.io/ --max-pages 20
    uv run scripts/webflow/webflow_to_jekyll.py my-site.webflow.zip --force     # replace an earlier theme folder
"""

import argparse
import copy
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse as up
import urllib.request as ur
import warnings
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import yaml
from bs4 import BeautifulSoup, Comment, NavigableString, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)  # sitemap.xml

USER_AGENT = "webflow-to-jekyll/1.0 (personal site tooling)"
PAGE_DELAY_SECONDS = 0.3
MAX_RETRIES = 4
MAX_LIST_PAGES = 100  # safety stop when following a CMS list's "next" links
MARKER_FILE = ".webflow-to-jekyll"  # proves a folder was made by this script

# Hosts Webflow serves site files from. Anything else (Google Fonts, jsDelivr,
# YouTube ...) stays a normal external link.
ASSET_HOSTS = {
    "cdn.prod.website-files.com", "assets.website-files.com",
    "assets-global.website-files.com", "global-uploads.webflow.com",
    "uploads-ssl.webflow.com", "uploads.webflow.com",
    "d3e54v103j8qbb.cloudfront.net", "daks2k3a4ib2z.cloudfront.net",
}
ASSET_URL_RE = re.compile(
    r"(?:https?:)?//(?:" + "|".join(re.escape(h) for h in sorted(ASSET_HOSTS))
    + r")/(?:[^\s\"'<>\\()]|\([^\s\"'<>\\()]*\))+")
KINDS = {
    "css": {"css"}, "js": {"js", "mjs"},
    "fonts": {"woff", "woff2", "ttf", "otf", "eot"},
    "images": {"png", "jpg", "jpeg", "gif", "svg", "webp", "avif", "ico", "bmp"},
    "media": {"mp4", "webm", "mov", "ogv", "mp3", "wav", "ogg", "m4a"},
}
EXT_FROM_TYPE = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
                 "image/gif": "gif", "image/svg+xml": "svg", "image/avif": "avif",
                 "text/css": "css", "text/javascript": "js", "application/javascript": "js"}
# Names Jekyll or Liquid already use, so a field cannot be called this.
RESERVED = {"content", "url", "id", "title", "date", "path", "slug", "layout", "excerpt",
            "collection", "permalink", "name", "categories", "tags", "size", "first", "last",
            "next", "previous", "output", "published", "description", "image", "wf_page",
            "body_class", "extra_head", "extra_scripts"}
DYNAMIC_SKIP = {"401", "search"}


class SkipItem(Exception):
    """Raised for things skipped on purpose (not errors)."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def slugify(text: str, sep: str = "-") -> str:
    return re.sub(r"[^a-z0-9]+", sep, text.lower()).strip(sep)


def fetch(url: str):
    """GET a URL with retry on 429/5xx and dropped connections. Returns (bytes, type, final url)."""
    delay = 2.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            req = ur.Request(url, headers={"User-Agent": USER_AGENT})
            with ur.urlopen(req, timeout=60) as r:
                return r.read(), r.headers.get_content_type(), r.geturl()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == MAX_RETRIES:
                raise
            ra = e.headers.get("Retry-After", "")
            time.sleep(min(float(ra), 120) if ra.isdigit() else delay)
        except (urllib.error.URLError, OSError):
            if attempt == MAX_RETRIES:
                raise
            time.sleep(delay)
        delay *= 2


def classes(el: Tag) -> list:
    c = el.get("class") or []
    return c.split() if isinstance(c, str) else list(c)


def kids(el: Tag) -> list:
    """Children that matter: tags and non-blank text."""
    return [c for c in el.children
            if isinstance(c, Tag) or (isinstance(c, NavigableString)
                                      and not isinstance(c, Comment) and c.strip())]


def dump_yaml(data) -> str:
    class D(yaml.SafeDumper):
        pass

    def as_str(dumper, s):
        return dumper.represent_scalar("tag:yaml.org,2002:str", s,
                                       style="|" if "\n" in s else None)
    D.add_representer(str, as_str)
    return yaml.dump(data, Dumper=D, allow_unicode=True, sort_keys=False, width=10 ** 6)


# --------------------------------------------------------------------------
# Liquid inside parsed HTML
#
# Liquid is put into the tree as private-use markers and swapped in after the
# page's own "{{" and "{%" have been escaped, so the two never get mixed up.
# --------------------------------------------------------------------------

class Liquid:
    def __init__(self):
        self.codes = []

    def mark(self, code: str) -> str:
        self.codes.append(code)
        return f"\ue000{len(self.codes) - 1}\ue001"

    def cond_attr(self, el: Tag, cond: str, attr: str, value: str):
        """Add an attribute that is only written when cond holds."""
        el[self.mark(f'{{% if {cond} %}}{attr}="{value}"{{% endif %}}')] = ""

    def render(self, html: str) -> str:
        html = escape_liquid(html)
        html = add_baseurl(html)
        html = re.sub(r'\ue000(\d+)\ue001=""', lambda m: self.codes[int(m[1])], html)
        return re.sub(r" ?\ue000(\d+)\ue001",
                      lambda m: (m[0][0] if m[0][0] == " " and not
                                 self.codes[int(m[1])].startswith("{% if") else "")
                      + self.codes[int(m[1])], html)


def escape_liquid(text: str) -> str:
    return re.sub(r"\{\{|\{%", lambda m: '{{ "' + m[0] + '" }}', text)


LOCAL_ATTR_RE = re.compile(r'(\s(?:href|src|poster|action|data-src|data-poster-url)=")(/(?!/)[^"]*")')
LOCAL_ASSET_RE = re.compile(r'(?<![\w}/.-])/assets/(?=(?:css|js|fonts|images|media|files)/)')


def add_baseurl(html: str) -> str:
    """Prefix root-relative links with site.baseurl so project pages work."""
    html = LOCAL_ATTR_RE.sub(r"\1{{ site.baseurl }}\2", html)
    return LOCAL_ASSET_RE.sub("{{ site.baseurl }}/assets/", html)


# Same job for HTML kept in YAML, which Liquid does not read: done by filters.
HTML_FILTER = (" | replace: 'href=\"/', base_href | replace: 'src=\"/', base_src"
               " | replace: ' /assets/', base_space | replace: '(/assets/', base_paren"
               " | replace: \"'/assets/\", base_quote | replace: '\"/assets/', base_dquote")
BASE_ASSIGNS = (
    "{%- assign base_href = 'href=\"' | append: site.baseurl | append: '/' -%}\n"
    "{%- assign base_src = 'src=\"' | append: site.baseurl | append: '/' -%}\n"
    "{%- assign base_space = ' ' | append: site.baseurl | append: '/assets/' -%}\n"
    "{%- assign base_paren = '(' | append: site.baseurl | append: '/assets/' -%}\n"
    "{%- assign base_quote = \"'\" | append: site.baseurl | append: '/assets/' -%}\n"
    "{%- assign base_dquote = '\"' | append: site.baseurl | append: '/assets/' -%}\n")


# --------------------------------------------------------------------------
# Assets
# --------------------------------------------------------------------------

class Assets:
    """Copies or downloads every site file into assets/ and remembers its new path."""

    def __init__(self, out: Path, root, log):
        self.out, self.root, self.log = out, root, log
        self.map = {}      # source key -> "/assets/..." path
        self.used = {}     # "/assets/..." path -> source key
        self.queue = []    # keys waiting to be saved

    def local(self, key: str) -> str:
        """Return the new path for a source (full URL, or path inside the export)."""
        if key.startswith("http"):
            key = key.split("#")[0]
            if "cloudfront.net" in key:
                key = key.split("?")[0]
        if key in self.map:
            return self.map[key]
        path = up.unquote(up.urlsplit(key).path if key.startswith("http") else key)
        name = path.rsplit("/", 1)[-1]
        stem, _, ext = name.rpartition(".")
        if not stem:
            stem, ext = name, ""
        ext = ext.lower()
        kind = next((k for k, v in KINDS.items() if ext in v), "files")
        m = re.match(r"^([0-9a-f]{24})_(.+)$", stem)
        ident, stem = (m[1], m[2]) if m else ("", stem)
        base = slugify(up.unquote(stem)) or "file"
        dot = f".{ext}" if ext else ""
        rel, n = f"/assets/{kind}/{base}{dot}", 2
        if rel in self.used and ident:
            rel = f"/assets/{kind}/{base}-{ident}{dot}"
        while rel in self.used:
            rel, n = f"/assets/{kind}/{base}-{n}{dot}", n + 1
        self.map[key], self.used[rel] = rel, key
        self.queue.append(key)
        return rel

    def rewrite(self, text: str) -> str:
        """Point every Webflow file URL in a string at the local copy."""
        def swap(m):
            url = m[0].replace("&amp;", "&")
            tail = re.search(r"[,;]+$", url)  # srcset comma, CSS semicolon
            tail = tail[0] if tail else ""
            url = url[: len(url) - len(tail)] if tail else url
            if not up.urlsplit(url).path.strip("/"):
                return m[0]
            return self.local("https:" + url if url.startswith("//") else url) + tail
        return ASSET_URL_RE.sub(swap, text)

    def css(self, text: str, key: str) -> str:
        """Rewrite url(...) in a stylesheet, relative to assets/css/."""
        def swap(m):
            u = m[1].strip().strip("'\"")
            if not u or u.startswith(("data:", "#", "/assets/")):
                return m[0]
            frag = "#" + u.split("#", 1)[1] if "#" in u else ""
            if key.startswith("http"):
                full = up.urljoin(key, u)
                if up.urlsplit(full).netloc not in ASSET_HOSTS:
                    return m[0]
            elif re.match(r"^(https?:)?//", u):
                full = "https:" + u if u.startswith("//") else u
                if up.urlsplit(full).netloc not in ASSET_HOSTS:
                    return m[0]
            else:
                full = export_path(key, u)
                if full is None or not (self.root / full).is_file():
                    self.log["warnings"].append((u, f"file named in {key} is not in the export"))
                    return m[0]
            return f'url("..{self.local(full)[len("/assets"):]}{frag}")'
        return re.sub(r"url\(((?:\"[^\"]*\"|'[^']*'|[^)\"'])*)\)", swap, text)

    def save_all(self):
        """Save queued files. CSS is read first because it names more files."""
        while self.queue:
            batch, self.queue = self.queue, []
            with ThreadPoolExecutor(8) as pool:
                for key, result in zip(batch, pool.map(self._read, batch)):
                    rel = self.map[key]
                    if isinstance(result, Exception):
                        self.log["errors"].append((key, f"file not saved: {result}"))
                        continue
                    if rel.endswith(".css"):
                        result = self.css(result.decode("utf-8", "replace"), key).encode()
                    dest = self.out / rel.lstrip("/")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(result)
                    self.log["assets"].append((key, f"{rel.lstrip('/')} ({len(result):,} bytes)"))
            print(f"  files saved: {len(self.log['assets'])}")

    def _read(self, key):
        try:
            if key.startswith("http"):
                return fetch(key)[0]
            return (self.root / key).read_bytes()
        except Exception as e:  # one bad file must not stop the run
            return e


def export_path(base: str, ref: str):
    """Resolve a relative link inside the export; None if it leaves the folder."""
    ref = up.unquote(ref.split("#")[0].split("?")[0])
    parts = [] if ref.startswith("/") else base.split("/")[:-1]
    for p in ref.split("/"):
        if p == "..":
            if not parts:
                return None
            parts.pop()
        elif p not in ("", "."):
            parts.append(p)
    return "/".join(parts)


# --------------------------------------------------------------------------
# Reading the site
# --------------------------------------------------------------------------

class Page:
    def __init__(self, source, path, soup):
        self.source = source      # URL, or file path inside the export
        self.path = path          # "/", "/about", "/blog/post"
        self.soup = soup
        html = soup.html
        self.collection = html.get("data-wf-collection") if html else None
        self.item_slug = html.get("data-wf-item-slug") if html else None
        self.wf_page = html.get("data-wf-page", "") if html else ""
        self.fields = {}

    @property
    def permalink(self):
        if self.path == "/404":
            return "/404.html"
        return "/" if self.path == "/" else self.path + "/"

    @property
    def slug(self):
        return slugify(self.path) or "home"


def parse(data) -> BeautifulSoup:
    return BeautifulSoup(data, "html.parser")


def read_export(root: Path, log) -> list:
    pages = []
    for f in sorted(root.rglob("*.html")):
        rel = f.relative_to(root).as_posix()
        try:
            if f.stem in DYNAMIC_SKIP:
                raise SkipItem("password or search page: needs Webflow hosting")
            soup = parse(f.read_bytes())
            if not soup.body:
                raise SkipItem("no <body>")
            path = "/" + rel[:-5]
            if path == "/index" or path.endswith("/index"):
                path = path[:-6] or "/"
            pages.append(Page(rel, path, soup))
        except SkipItem as e:
            log["skipped"].append((rel, str(e)))
        except Exception as e:
            log["errors"].append((rel, f"page not read: {e}"))
    pages.sort(key=lambda p: (p.path != "/", p.path))
    return pages


def crawl(start: str, max_pages: int, log) -> list:
    """Read a published site: its sitemap plus every internal link found."""
    data, _, final = fetch(start)
    origin = "{0.scheme}://{0.netloc}".format(up.urlsplit(final))

    def norm(href, base):
        u = up.urlsplit(up.urljoin(base, href))
        if f"{u.scheme}://{u.netloc}" != origin:
            return None
        return u.path.rstrip("/") or "/"

    todo, seen, pages = [], set(), []

    def add(path):
        if path and path not in seen:
            seen.add(path)
            todo.append(path)

    add("/")
    add(norm(final, final))
    try:
        for loc in parse(fetch(origin + "/sitemap.xml")[0]).find_all("loc"):
            add(norm(loc.get_text(strip=True), origin))
    except Exception as e:
        log["warnings"].append((origin + "/sitemap.xml", f"no sitemap read, following links only ({e})"))
    while todo:
        path = todo.pop(0)
        url = origin + path
        if len(pages) >= max_pages:
            log["skipped"].append((url, f"over --max-pages {max_pages}"))
            continue
        try:
            if path.strip("/") in DYNAMIC_SKIP:
                raise SkipItem("password or search page: needs Webflow hosting")
            data, ctype, _ = fetch(up.quote(url, safe=":/%"))
            if ctype != "text/html":
                raise SkipItem(f"not a page ({ctype})")
            soup = parse(data)
            if not soup.body:
                raise SkipItem("no <body>")
            join_list_pages(soup, url, log)
            pages.append(Page(url, path, soup))
            print(f"  page {len(pages)}: {path}")
            for a in soup.find_all("a", href=True):
                if not a["href"].startswith(("#", "mailto:", "tel:", "javascript:")):
                    add(norm(a["href"], url))
        except SkipItem as e:
            log["skipped"].append((url, str(e)))
        except Exception as e:
            log["errors"].append((url, f"page not read: {e}"))
        time.sleep(PAGE_DELAY_SECONDS)
    return pages


def join_list_pages(soup, url, log):
    """Follow a CMS list's 'next' links and put all its items on one page."""
    for i, wrap in enumerate(soup.select(".w-dyn-list")):
        nav = wrap.select_one(".w-pagination-wrapper")
        items = wrap.select_one(".w-dyn-items")
        nxt = wrap.select_one("a.w-pagination-next[href]")
        seen, start = set(), len(items.find_all(recursive=False)) if items else 0
        try:
            while items and nxt and nxt["href"] not in seen and len(seen) < MAX_LIST_PAGES:
                seen.add(nxt["href"])
                more = parse(fetch(up.urljoin(url, nxt["href"]))[0]).select(".w-dyn-list")
                if i >= len(more) or not more[i].select_one(".w-dyn-items"):
                    break
                for item in list(more[i].select_one(".w-dyn-items").find_all(recursive=False)):
                    items.append(item.extract())
                nxt = more[i].select_one("a.w-pagination-next[href]")
                time.sleep(PAGE_DELAY_SECONDS)
        except Exception as e:
            log["errors"].append((url, f"CMS list {i + 1}: later pages not read: {e}"))
        if nav:
            nav.decompose()
            total = len(items.find_all(recursive=False)) if items else 0
            log["warnings"].append((url, f"paged CMS list joined onto one page ({start} -> {total} items)"))


# --------------------------------------------------------------------------
# Cleaning and links
# --------------------------------------------------------------------------

def clean(page: Page, assets: Assets, paths: set, origins: set, log):
    """Drop Webflow-only markup and point links at the new site."""
    soup = page.soup
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for el in soup.select("a.w-webflow-badge, meta[name=generator]"):
        el.decompose()
    for link in soup.select('link[rel="preconnect"], link[rel="canonical"], link[rel="alternate"]'):
        if "preconnect" not in (link.get("rel") or []) or \
                up.urlsplit(link.get("href", "")).netloc in ASSET_HOSTS:
            link.decompose()
    for el in soup.find_all(True):
        for a in ("href", "src", "poster", "srcset", "style", "content", "data-src",
                  "data-poster-url", "data-video-urls"):
            if not el.get(a):
                continue
            v = assets.rewrite(el[a])
            if v == el[a] and assets.root:
                v = export_asset(v, page.source, assets, a, log)
            if a == "href" and el.name in ("a", "area", "link"):
                v = page_link(v, page, paths, origins)
            el[a] = v
        if el.name in ("script", "link"):
            local = el.get("src", el.get("href", "")).startswith("/assets/")
            if local and el.get("integrity"):
                del el["integrity"]
            if local and el.get("crossorigin") is not None:
                del el["crossorigin"]
        if el.name in ("script", "style") and el.string:
            text = assets.rewrite(el.string)
            if el.name == "style" and assets.root:
                text = export_asset(text, page.source, assets, "style", log)
            el.string.replace_with(type(el.string)(text))
    for form in soup.select(".w-form form"):
        if form.get("fs-cmsfilter-element") or form.select("[fs-cmssort-element]"):
            continue
        if not form.get("action"):
            log["warnings"].append((page.source, f"form '{form.get('data-name') or form.get('id')}' "
                                    "sends to Webflow; set its action to a form service"))
    if soup.select(".w-commerce-commercecartwrapper, .w-commerce-commerceaddtocartform"):
        log["warnings"].append((page.source, "ecommerce parts will not work outside Webflow"))


def export_asset(value, source, assets, attr, log):
    """Map relative file links inside an export ('images/a.png 500w, ...') to assets/."""
    def one(ref):
        if not ref or re.match(r"^([a-z][a-z0-9+.-]*:|//|#|/assets/)", ref, re.I) or ref.split("#")[0].endswith(".html"):
            return ref
        p = export_path(source, ref)
        return assets.local(p) if p and (assets.root / p).is_file() else ref
    if attr in ("srcset", "data-video-urls"):
        parts = [p.strip().split(" ", 1) for p in value.split(",")]
        return ", ".join(" ".join([one(p[0]), *p[1:]]) for p in parts) if attr == "srcset" \
            else ",".join(one(p[0]) for p in parts)
    if attr == "style":
        return re.sub(r"url\(([^)]*)\)", lambda m: "url('" + one(m[1].strip("'\" ")) + "')", value)
    if attr == "content":
        return value
    return one(value)


def page_link(href, page, paths, origins):
    """Internal page links become root-relative permalinks."""
    if href.startswith(("/assets/", "#")) or re.match(r"^(mailto|tel|javascript|data|sms):", href, re.I):
        return href
    if page.source.startswith("http"):
        u = up.urlsplit(up.urljoin(page.source, href))
        if f"{u.scheme}://{u.netloc}" not in origins:
            return href
        path = u.path.rstrip("/") or "/"
    else:
        u = up.urlsplit(href)
        if u.scheme or u.netloc:
            return href
        path = "/" + (export_path(page.source, u.path) or "")
        path = re.sub(r"(/index)?\.html$", "", path) or "/"
        path = "/" if path == "/index" else path
    if path not in paths:
        return href
    tail = ("?" + u.query if u.query else "") + ("#" + u.fragment if u.fragment else "")
    return ("/" if path == "/" else path + "/") + tail


# --------------------------------------------------------------------------
# Comparing repeated blocks: what stays the same is design, what differs is data
# --------------------------------------------------------------------------

class Template:
    """Merge matching elements into one Liquid template plus one row per element."""

    def __init__(self, liquid: Liquid, var: str, count: int, reserved=()):
        self.lq, self.var, self.reserved = liquid, var, set(reserved)
        self.rows = [{} for _ in range(count)]
        self.names = {}
        self.force = count == 1  # one sample: treat every value as data

    def field(self, name: str, values: list) -> str:
        name = slugify(name, "_") or "field"
        if name[0].isdigit():
            name = "f_" + name
        if name in self.reserved:
            name += "_text"
        base, n = name, 2
        while name in self.names:
            if self.names[name] == values:
                return name
            name, n = f"{base}_{n}", n + 1
        self.names[name] = values
        for row, v in zip(self.rows, values):
            if v not in (None, ""):
                row[name] = v
        return name

    def merge(self, els: list, label: str = ""):
        """Turn els[0] into the template, reading differences from all of els."""
        first = els[0]
        name = self.guess(first, label)
        bodies = [kids(e) for e in els]
        text_only = all(all(isinstance(c, NavigableString) for c in b) for b in bodies)
        inner = None
        if text_only and first.name not in ("script", "style"):
            values = [" ".join(e.get_text().split()) for e in els]
            if len(set(values)) > 1 or (self.force and values[0]):
                inner = self.field(name, values)
                first.clear()
                first.append(self.lq.mark(f"{{{{ {self.var}.{inner} | escape }}}}"))
        elif "w-richtext" in classes(first) or first.name == "svg" or \
                len({tuple(getattr(c, "name", None) or "#" for c in b) for b in bodies}) > 1:
            values = [e.decode_contents().strip() for e in els]
            if len(set(values)) > 1 or self.force and first.name != "svg":
                inner = self.field(name, values)
                first.clear()
                first.append(self.lq.mark(f"{{{{ {self.var}.{inner}{HTML_FILTER} }}}}"))
        else:
            static = ""
            for group in list(zip(*bodies)):
                if isinstance(group[0], Tag):
                    self.merge(list(group), static)
                    texts = {g.get_text(" ", strip=True) for g in group}
                    t = texts.pop() if len(texts) == 1 else ""
                    static = t if 0 < len(t) <= 30 and "\ue000" not in t else ""
                else:
                    values = [str(g).strip() for g in group]
                    if len(set(values)) > 1 or self.force:
                        f = self.field(name, values)
                        group[0].replace_with(NavigableString(
                            " " + self.lq.mark(f"{{{{ {self.var}.{f} | escape }}}}") + " "))
        self.attributes(els, name, inner)

    def guess(self, el, label):
        for a, v in el.attrs.items():
            if re.match(r"^fs-\w+-field$", a) and v:
                return v
        if label:
            return label
        for c in classes(el):
            if not c.startswith(("w-", "div-block", "text-block", "link-block")) and "\ue000" not in c:
                return re.sub(r"-\d+$", "", c)
        return {"img": "image", "a": "link", "p": "text"}.get(el.name, el.name)

    def attributes(self, els, name, inner):
        first = els[0]
        tokens = [classes(e) for e in els]
        if any(tokens):
            shared = [t for t in tokens[0] if all(t in x for x in tokens)]
            extra = [" ".join(t for t in x if t not in shared) for x in tokens]
            if inner and self.force and "w-dyn-bind-empty" in shared:
                shared.remove("w-dyn-bind-empty")
                extra = ["w-dyn-bind-empty"]
            if any(extra):
                if inner and set(extra) <= {"", "w-dyn-bind-empty"}:
                    m = self.lq.mark(f"{{% if {self.var}.{inner} == nil %}} w-dyn-bind-empty{{% endif %}}")
                else:
                    f = self.field(name + "_class", extra)
                    m = self.lq.mark(f"{{% if {self.var}.{f} %}} {{{{ {self.var}.{f} }}}}{{% endif %}}")
                first["class"] = " ".join(shared) + m
        data_attrs = {"href", "src", "alt", "srcset", "sizes", "style"}
        for a in list(dict.fromkeys(k for e in els for k in e.attrs)):
            if a == "class" or "\ue000" in a:
                continue
            values = [e.get(a) for e in els]
            same = len({str(v) for v in values}) == 1
            if same and not (self.force and a in ("href", "src", "alt") and values[0]):
                continue
            if a in ("id", "data-w-id") and not same:
                continue  # Webflow's own ids; the first one is enough
            if first.name == "img" and name in ("image", "img") or first.name != "img" and a not in data_attrs:
                base = name
            else:
                base = name
            if first.name == "img":
                base = "image" if a == "src" else f"image_{a}"
                if "image" in self.reserved and a == "src":
                    base = "main_image"
            else:
                base = f"{base}_{'url' if a == 'href' else slugify(a, '_')}"
            f = self.field(base, values)
            ref = f"{self.var}.{f}"
            if a in ("href", "src", "poster"):
                known = [v for v in values if v]
                # relative_url leaves full links alone but would break "#top"
                rel = "" if any(v.startswith("#") for v in known) else " | relative_url"
                code = f"{{{{ {ref}{rel} | escape }}}}"
            elif a == "srcset":
                code = f"{{{{ {ref} | prepend: ' '{HTML_FILTER} | strip | escape }}}}"
            elif a == "style":
                code = f"{{{{ {ref}{HTML_FILTER} | escape }}}}"
            else:
                code = f"{{{{ {ref} | escape }}}}"
            if all(v is not None for v in values) and a in ("alt",):
                first[a] = self.lq.mark(code)
            else:
                if a in first.attrs:
                    del first[a]
                self.lq.cond_attr(first, ref, a, code)


def convert_lists(page: Page, liquid: Liquid, data: dict, log):
    """Replace each filled CMS list with a loop over a _data file."""
    for wrap in page.soup.select(".w-dyn-items"):
        if wrap.find_parent(class_="w-dyn-items") or not wrap.parent:
            continue
        items = [c for c in wrap.find_all(True, recursive=False) if "w-dyn-item" in classes(c)]
        if not items:
            continue
        own = next((re.sub(r"-\d+$", "", c) for c in classes(wrap) + classes(wrap.parent)
                    if not c.startswith("w-") and not re.match(r"^collection-list", c)), "")
        base = slugify(own, "_") or f"{slugify(page.slug, '_')}_items"
        tpl = Template(liquid, "item", len(items), {"size", "first", "last"})
        tpl.merge(items)
        name, n = base, 2
        while name in data and data[name] != tpl.rows:
            name, n = f"{base}_{n}", n + 1
        data[name] = tpl.rows
        for extra in items[1:]:
            extra.decompose()
        items[0].insert_before(NavigableString(liquid.mark(f"{{% for item in site.data.{name} %}}") + "\n"))
        items[0].insert_after(NavigableString("\n" + liquid.mark("{% endfor %}")))
        log["lists"].append((page.source, f"_data/{name}.yml ({len(tpl.rows)} items; fields: "
                             f"{', '.join(tpl.names) or 'none'})"))
    for wrap in page.soup.select(".w-dyn-list"):
        if wrap.select_one(".w-dyn-empty") and not wrap.select_one(".w-dyn-item"):
            log["warnings"].append((page.source, "CMS list is empty (a code export leaves CMS "
                                    "content out; use the live link to keep it)"))


# --------------------------------------------------------------------------
# Splitting pages into layout parts
# --------------------------------------------------------------------------

def neutral(el: Tag) -> str:
    """Element as text, ignoring which nav link is marked current."""
    e = copy.copy(el)
    for a in [e, *e.find_all(True)]:
        if a.get("aria-current") is not None:
            del a["aria-current"]
        c = [x for x in classes(a) if x != "w--current"]
        if a.get("class") is not None:
            a["class"] = c
    return str(e)


def looks_like(el: Tag, kind: str) -> bool:
    words = {"header": r"(^|[-_])(nav|navbar|header|navigation|topbar)([-_]|$)",
             "footer": r"(^|[-_])footer([-_]|$)"}[kind]
    if el.name in {"header": ("nav", "header"), "footer": ("footer",)}[kind] or \
            (kind == "header" and "w-nav" in classes(el)):
        return True
    return any(re.search(words, c) for c in classes(el) if not c.startswith("hero"))


def split_body(pages: list, log):
    """Find the wrapper, header, footer and scripts shared by the pages."""
    lists = []
    for p in pages:
        scripts = [e for e in p.soup.body.find_all(["script", "noscript"], recursive=False)]
        for s in scripts:
            s.extract()
        lists.append(scripts)
    first_keys = [str(s) for s in lists[0]]
    shared_scripts = [k for k in first_keys if all(k in {str(s) for s in l} for l in lists)]
    for p, l in zip(pages, lists):
        p.extra_scripts = "\n".join(str(s) for s in l if str(s) not in shared_scripts)

    # One wrapper div around everything stays in the layout.
    wrappers, roots = [], [p.soup.body for p in pages]
    while all(len(kids(r)) == 1 and isinstance(kids(r)[0], Tag) and kids(r)[0].name in ("div", "main")
              and len(kids(kids(r)[0])) > 1 for r in roots):
        inner = [kids(r)[0] for r in roots]
        if len({(e.name, str(e.attrs)) for e in inner}) > 1:
            break
        wrappers.append(inner[0])
        roots = inner

    tops = [[k for k in kids(r)] for r in roots]
    header, footer = [], []
    main_pages = [i for i, p in enumerate(pages) if p.path != "/404"] or [0]
    ref = tops[main_pages[0]]

    def share(index):
        """Pages that hold the same element at this position."""
        el = ref[index]
        if not isinstance(el, Tag):
            return 0
        key = neutral(el)
        return sum(1 for i in main_pages if len(tops[i]) >= abs(index if index < 0 else index + 1)
                   and isinstance(tops[i][index], Tag) and neutral(tops[i][index]) == key)

    several = len(main_pages) > 1
    need = max(2, len(main_pages) * 0.6)
    i = 0
    while i < len(ref) and isinstance(ref[i], Tag):
        if several and share(i) >= need or not several and looks_like(ref[i], "header"):
            header.append(ref[i])
            i += 1
        else:
            break
    j = -1
    while len(ref) + j >= i and isinstance(ref[j], Tag):
        if several and share(j) >= need or not several and looks_like(ref[j], "footer"):
            footer.insert(0, ref[j])
            j -= 1
        else:
            break
    if several and len(header) + len(footer) == len(ref):  # identical pages: keep some content
        header, footer = header[:1], footer[-1:] if len(footer) > 1 else []
    head_keys, foot_keys = [neutral(e) for e in header], [neutral(e) for e in footer]
    for p, top in zip(pages, tops):
        keys = [neutral(t) if isinstance(t, Tag) else None for t in top]
        p.has_header = keys[: len(head_keys)] == head_keys
        p.has_footer = not foot_keys or keys[-len(foot_keys):] == foot_keys
        lo = len(head_keys) if p.has_header else 0
        hi = len(top) - len(foot_keys) if p.has_footer else len(top)
        p.main = top[lo:hi]
        if head_keys and not p.has_header:
            log["warnings"].append((p.source, "has its own header, kept inside the page"))
        if foot_keys and not p.has_footer:
            log["warnings"].append((p.source, "has its own footer, kept inside the page"))
    if not header:
        log["warnings"].append((pages[0].source, "no shared header found; _includes/header.html is empty"))
    if not footer:
        log["warnings"].append((pages[0].source, "no shared footer found; _includes/footer.html is empty"))
    return wrappers, header, footer, shared_scripts


def current_links(els, liquid: Liquid):
    """Make 'you are here' link styling follow the page being shown."""
    for el in els:
        for a in [el, *el.find_all(True)]:
            if a.name != "a":
                continue
            a["class"] = [c for c in classes(a) if c != "w--current"]
            if a.get("aria-current") is not None:
                del a["aria-current"]
            href = a.get("href", "")
            if href.startswith("/") and not href.startswith("/assets/") and "#" not in href:
                a["class"] = " ".join(a["class"]) + liquid.mark(
                    f"{{% if page.url == '{href}' %}} w--current{{% endif %}}")
                liquid.cond_attr(a, f"page.url == '{href}'", "aria-current", "page")
            elif not a["class"]:
                del a["class"]


def split_head(pages: list):
    """Pull title and description out, and find the head tags every page shares."""
    lists = []
    for p in pages:
        head = p.soup.head
        p.title = p.description = p.image = ""
        tags = []
        for el in (head.find_all(True, recursive=False) if head else []):
            key = (el.get("name") or el.get("property") or "").lower()
            if el.name == "title":
                p.title = " ".join(el.get_text().split())
            elif el.name == "meta" and key == "description":
                p.description = el.get("content", "")
            elif el.name == "meta" and key == "og:image":
                p.image = el.get("content", "")
            elif el.name == "meta" and (el.get("charset") or key.startswith(("og:", "twitter:"))
                                        or key == "viewport"):
                pass  # written by the head include
            else:
                tags.append(str(el))
        lists.append(tags)
    shared = [t for t in lists[0] if all(t in l for l in lists)]
    for p, l in zip(pages, lists):
        p.extra_head = "\n".join(t for t in l if t not in shared)
    return shared


# --------------------------------------------------------------------------
# Writing the theme
# --------------------------------------------------------------------------

def front_matter(p: Page, layout: str, extra=None) -> str:
    fm = {"layout": layout, "title": p.title or p.slug}
    if extra is None or p.permalink == "/404.html":
        fm["permalink"] = p.permalink
    for k in ("description", "image", "extra_head", "extra_scripts"):
        if getattr(p, k, ""):
            fm[k] = getattr(p, k)
    if p.wf_page:
        fm["wf_page"] = p.wf_page
    body = " ".join(classes(p.soup.body))
    if body:
        fm["body_class"] = body
    if not p.has_header:
        fm["hide_header"] = True
    if not p.has_footer:
        fm["hide_footer"] = True
    fm.update(extra or {})
    return "---\n" + dump_yaml(fm) + "---\n"


def write(out: Path, rel: str, text: str):
    dest = out / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text.rstrip() + "\n", encoding="utf-8")


def write_collections(pages, out, liquid, log):
    """CMS item pages from a live site -> one layout plus one file per item."""
    groups, made = {}, []
    for p in pages:
        if p.collection and p.item_slug:
            groups.setdefault(p.collection, []).append(p)
    for group in groups.values():
        shapes = {tuple(getattr(m, "name", None) or "#" for m in p.main) for p in group}
        if len(group) < 2 or len(shapes) > 1:
            continue
        parent = {p.path.rsplit("/", 1)[0] for p in group}
        name = slugify(parent.pop().strip("/"), "_") if len(parent) == 1 else ""
        if not name or name in ("posts", "drafts", "data", "layouts", "includes", "sass", "site", "assets"):
            name = f"{name or 'cms'}_items"
        tpl = Template(liquid, "page", len(group), RESERVED)
        for part in zip(*[p.main for p in group]):
            if isinstance(part[0], Tag):
                tpl.merge(list(part))
        rich = next((f for f, v in tpl.names.items()
                     if any(x and re.search(r"<(p|h\d|ul|figure)\b", x) for x in v)), None)
        body = "\n".join(str(m) for m in group[0].main)
        html = liquid.render(body)
        if rich:
            html = html.replace(f"{{{{ page.{rich}{HTML_FILTER} }}}}", "{{ content }}")
            html = html.replace(f"{{% if page.{rich} == nil %}}", "{% if content == '' %}")
        write(out, f"_layouts/{name}.html", "---\nlayout: default\n---\n" + BASE_ASSIGNS + html)
        for p, row in zip(group, tpl.rows):
            text = add_baseurl(escape_liquid(row.pop(rich, ""))) if rich else ""
            slug = p.path.rsplit("/", 1)[1]
            write(out, f"_{name}/{slug}.html",
                  front_matter(p, name, {"permalink": p.permalink, **row}) + text)
            log["pages"].append((p.source, f"_{name}/{slug}.html"))
            p.done = True
        made.append(name)
    return made


def cms_template(p: Page, liquid: Liquid) -> str:
    """An export's empty 'detail_...' page -> a layout filled from front matter."""
    seen = set()
    for m in p.main:
        if not isinstance(m, Tag):
            continue
        for el in [m, *m.find_all(True)]:
            if "w-dyn-bind-empty" not in classes(el):
                continue
            el["class"] = [c for c in classes(el) if c != "w-dyn-bind-empty"]
            if el.name == "img":
                if "image" not in seen:
                    seen.add("image")
                    el["src"] = liquid.mark("{{ page.image | relative_url }}")
                    el["alt"] = liquid.mark("{{ page.title | escape }}")
            elif "w-richtext" in classes(el) and "content" not in seen:
                seen.add("content")
                el.append(liquid.mark("{{ content }}"))
            elif "title" not in seen and el.name in ("h1", "h2", "h3"):
                seen.add("title")
                el.append(liquid.mark("{{ page.title | escape }}"))
            else:
                name = next((slugify(c, "_") for c in classes(el) if not c.startswith("w-")), el.name)
                name = name + "_text" if name in RESERVED else name
                el.append(liquid.mark(f"{{{{ page.{name} | escape }}}}"))
    html = liquid.render("\n".join(str(m) for m in p.main))
    if "content" not in seen:
        html += '\n<div class="w-container w-richtext">{{ content }}</div>'
    return html


def write_theme(pages, out: Path, name: str, liquid: Liquid, data: dict, source: str, log):
    shared_head = split_head(pages)
    wrappers, header, footer, scripts = split_body(pages, log)
    current_links(header + footer, liquid)
    home = pages[0]
    lang = home.soup.html.get("lang") or "en"
    site_id = home.soup.html.get("data-wf-site", "")

    write(out, "_includes/head.html", BASE_ASSIGNS + (
        '<meta charset="utf-8">\n'
        "<title>{{ page.title | default: site.title | escape }}</title>\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "{%- assign description = page.description | default: site.description -%}\n"
        '{% if description %}<meta name="description" content="{{ description | strip_html | escape }}">\n'
        '<meta property="og:description" content="{{ description | strip_html | escape }}">{% endif %}\n'
        '<meta property="og:title" content="{{ page.title | default: site.title | escape }}">\n'
        '<meta property="og:type" content="website">\n'
        '{% if page.image %}<meta property="og:image" content="{{ page.image | absolute_url }}">\n'
        '<meta name="twitter:card" content="summary_large_image">{% endif %}\n')
        + liquid.render("\n".join(shared_head))
        + "\n{% if page.extra_head %}{{ page.extra_head" + HTML_FILTER + " }}{% endif %}")
    write(out, "_includes/header.html", liquid.render("\n".join(str(e) for e in header)))
    write(out, "_includes/footer.html", liquid.render("\n".join(str(e) for e in footer)))
    write(out, "_includes/scripts.html", liquid.render("\n".join(scripts))
          + "\n{% if page.extra_scripts %}{{ page.extra_scripts" + HTML_FILTER + " }}{% endif %}")

    opening = closing = ""
    for w in wrappers:
        shell = copy.copy(w)
        shell.clear()
        tag = str(shell)
        end = f"</{w.name}>"
        opening += liquid.render(tag[: -len(end)]) + "\n"
        closing = end + "\n" + closing
    body_attrs = home.soup.body
    default_body = " ".join(classes(body_attrs))
    # Webflow's animations look the page up by these two ids.
    ids = (f' data-wf-page="{{{{ page.wf_page | default: \'{home.wf_page}\' }}}}"' if home.wf_page else "") + \
          (f' data-wf-site="{site_id}"' if site_id else "")
    write(out, "_layouts/default.html", f"""<!DOCTYPE html>
<html lang="{{{{ page.lang | default: '{lang}' }}}}"{ids}>
<head>
{{% include head.html %}}
</head>
<body class="{{{{ page.body_class | default: '{default_body}' }}}}">
{opening}{{% unless page.hide_header %}}{{% include header.html %}}{{% endunless %}}
{{{{ content }}}}
{{% unless page.hide_footer %}}{{% include footer.html %}}{{% endunless %}}
{closing}{{% include scripts.html %}}
</body>
</html>""")
    write(out, "_layouts/page.html", """---
layout: default
---
<section class="w-container">
  <h1>{{ page.title | escape }}</h1>
  <div class="w-richtext">{{ content }}</div>
</section>""")
    write(out, "_layouts/post.html", """---
layout: default
---
<article class="w-container">
  <h1>{{ page.title | escape }}</h1>
  <p><time datetime="{{ page.date | date_to_xmlschema }}">{{ page.date | date: "%B %-d, %Y" }}</time></p>
  {% if page.image %}<img src="{{ page.image | relative_url }}" alt="">{% endif %}
  <div class="w-richtext">{{ content }}</div>
</article>""")

    collections = write_collections(pages, out, liquid, log)
    for p in pages:
        if getattr(p, "done", False):
            continue
        try:
            stem = p.path.rsplit("/", 1)[1]
            if not p.source.startswith("http") and stem.startswith("detail_"):
                layout = slugify(stem[7:], "_") or "detail"
                if layout in ("default", "page", "post"):
                    layout += "_item"
                write(out, f"_layouts/{layout}.html", "---\nlayout: default\n---\n" + cms_template(p, liquid))
                log["pages"].append((p.source, f"_layouts/{layout}.html (CMS template)"))
                continue
            rel = "index.html" if p.path == "/" else p.path.strip("/") + ".html"
            if rel.startswith("_"):
                rel = rel.lstrip("_")
            html = liquid.render("\n".join(str(m) for m in p.main))
            assigns = BASE_ASSIGNS if "base_href" in html else ""
            write(out, rel, front_matter(p, "default") + assigns + html)
            log["pages"].append((p.source, rel))
        except Exception as e:
            log["errors"].append((p.source, f"page not written: {e}"))

    for key, rows in data.items():
        write(out, f"_data/{key}.yml", dump_yaml(rows))

    config = {"title": home.title or name, "description": home.description,
              "url": "", "baseurl": ""}
    if collections:
        config["collections"] = {c: {"output": True} for c in collections}
    config["defaults"] = [{"scope": {"path": "", "type": "posts"}, "values": {"layout": "post"}}]
    config["exclude"] = ["README.md", "Gemfile", "Gemfile.lock", f"{name}.gemspec", "vendor"]
    write(out, "_config.yml", "# On a GitHub Pages project site, set baseurl to \"/your-repo-name\".\n"
          + dump_yaml(config))
    write(out, "Gemfile", 'source "https://rubygems.org"\n\ngem "jekyll", ">= 3.10", "< 5"\ngem "webrick"')
    write(out, ".gitignore", "_site/\n.jekyll-cache/\n.sass-cache/\nvendor/\nGemfile.lock")
    write(out, f"{name}.gemspec", f"""Gem::Specification.new do |spec|
  spec.name    = "{name}"
  spec.version = "0.1.0"
  spec.authors = ["TODO: your name"]
  spec.summary = "Jekyll theme converted from a Webflow site"
  spec.files   = Dir["{{assets,_data,_includes,_layouts}}/**/*", "_config.yml", "README.md"]
  spec.add_runtime_dependency "jekyll", ">= 3.10", "< 5"
end""")
    write(out, MARKER_FILE, "Made by webflow_to_jekyll.py. --force may replace this folder.")
    write_readme(out, name, source, data, collections)


def write_readme(out, name, source, data, collections):
    lines = [f"# {name}", "", f"Jekyll theme converted from {source}.", "",
             "## Publish on GitHub Pages", "",
             "1. Put these files at the top of a GitHub repository.",
             "2. In the repository, open **Settings > Pages**, choose **Deploy from a branch**, and pick your branch.",
             "3. If the address ends in the repository name, set `baseurl: \"/repository-name\"` in `_config.yml`.",
             "", "## What to edit", "",
             "- `_includes/header.html` and `_includes/footer.html`: parts shown on every page.",
             "- `_layouts/default.html`: the frame around every page.",
             "- `_layouts/page.html` and `_layouts/post.html`: plain layouts for new pages and blog posts. "
             "These are generic; Webflow has no matching design for them.",
             "- `assets/css/`: the Webflow styles."]
    if data:
        lines += ["", "## Lists", "", "Each entry in these files is one item on the page:", ""]
        lines += [f"- `_data/{k}.yml` ({len(v)} items)" for k, v in data.items()]
    if collections:
        lines += ["", "## Collections", "", "Each file is one page:", ""]
        lines += [f"- `_{c}/`, shown with `_layouts/{c}.html`" for c in collections]
    lines += ["", "## Before you publish", "",
              "Fonts, images and text were copied from the original site. Check that you have the right to use them. "
              "Font licenses often cover a single website."]
    write(out, "README.md", "\n".join(lines))


# --------------------------------------------------------------------------
# Results log and main
# --------------------------------------------------------------------------

def write_log(started: datetime, source: str, out, log) -> Path:
    finished = datetime.now()
    path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    n = 2
    while path.exists():
        path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}-{n}.txt")
        n += 1
    done = len(log["pages"]) + len(log["assets"])
    total = done + len(log["skipped"]) + len(log["errors"])
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.0f}s)",
             f"Input       : {source}", f"Output      : {out}", "",
             "SUMMARY", f"  Total items            : {total}",
             f"  Done this run          : {done} ({len(log['pages'])} pages, {len(log['assets'])} files)",
             "  Already done (skipped) : 0 (each run rebuilds the theme)",
             f"  Skipped on purpose     : {len(log['skipped'])}",
             f"  Errors                 : {len(log['errors'])}",
             f"  Warnings               : {len(log['warnings'])}"]
    for title, key in (("SUCCESSFUL: PAGES WRITTEN", "pages"), ("SUCCESSFUL: CMS LISTS TURNED INTO DATA", "lists"),
                       ("SUCCESSFUL: FILES SAVED", "assets"),
                       ("SKIPPED ON PURPOSE: NOT CONVERTIBLE OR OVER THE LIMIT", "skipped"),
                       ("ERRORS", "errors"), ("WARNINGS", "warnings")):
        lines += ["", f"{title} ({len(log[key])})"]
        for item, detail in log[key]:
            lines += [f"  {item}", f"      {detail}"]
        if not log[key]:
            lines.append("  (none)")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def prepare_out(out: Path, force: bool):
    if out.exists() and any(out.iterdir()):
        if not force:
            raise RuntimeError(f"{out} already exists; pass --force to replace it or --out for another folder")
        if not (out / MARKER_FILE).exists():
            raise RuntimeError(f"{out} was not made by this script, so --force will not replace it")
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)


def convert(args, log, tmp: Path):
    src = args.source
    is_url = bool(re.match(r"^https?://", src, re.I))
    root = None
    if is_url:
        base = up.urlsplit(src).netloc.removeprefix("www.").split(".")[0]
    else:
        path = Path(src)
        if not path.exists():
            raise RuntimeError(f"not found: {src}")
        base = re.sub(r"\.webflow$", "", path.stem if path.is_file() else path.name)
        root = path
        if path.is_file():
            zipfile.ZipFile(path).extractall(tmp)
            root = tmp
        tops = [d for d in root.iterdir() if not d.name.startswith(("__MACOSX", "."))]
        if len(tops) == 1 and tops[0].is_dir():
            root = tops[0]
    name = slugify(args.name or base) or "webflow-theme"
    out = Path(args.out or f"{name}-jekyll")
    args.result = out
    prepare_out(out, args.force)
    print(f"Reading {src}")
    pages = crawl(src, args.max_pages, log) if is_url else read_export(root, log)
    if not pages:
        raise RuntimeError("no pages found")
    assets, liquid, data = Assets(out, root, log), Liquid(), {}
    paths = {p.path for p in pages}
    origins = {"{0.scheme}://{0.netloc}".format(up.urlsplit(p.source)) for p in pages} if is_url else set()
    for p in pages:
        clean(p, assets, paths, origins, log)
        if not (p.collection and p.item_slug):
            convert_lists(p, liquid, data, log)
    write_theme(pages, out, name, liquid, data, src if is_url else Path(src).name, log)
    print("Saving files")
    assets.save_all()
    if args.zip:
        made = shutil.make_archive(str(out), "zip", root_dir=out)
        print(f"Zip  : {made}")


def main():
    ap = argparse.ArgumentParser(description="Turn a Webflow site into a Jekyll theme.")
    ap.add_argument("source", help="Webflow export .zip, unpacked export folder, or published site link")
    ap.add_argument("--out", help="theme folder to write (default: ./<name>-jekyll)")
    ap.add_argument("--name", help="theme name (default: from the file or site name)")
    ap.add_argument("--max-pages", type=int, default=200, help="most pages to read from a live site")
    ap.add_argument("--zip", action="store_true", help="also write the theme as a .zip")
    ap.add_argument("--force", action="store_true", help="replace a theme folder made by an earlier run")
    args = ap.parse_args()
    args.result = args.out or "(not written)"
    log = {k: [] for k in ("pages", "lists", "assets", "skipped", "errors", "warnings")}
    started = datetime.now()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            convert(args, log, Path(tmp))
    except Exception as e:  # the log is written even when the whole run fails
        log["errors"].append((args.source, f"{type(e).__name__}: {e}"))
        print(f"ERROR: {e}", file=sys.stderr)
    path = write_log(started, args.source, args.result, log)
    print(f"Theme: {args.result}\nPages: {len(log['pages'])}  Files: {len(log['assets'])}  "
          f"Errors: {len(log['errors'])}  Warnings: {len(log['warnings'])}\nLog  : {path}")
    return 1 if log["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
