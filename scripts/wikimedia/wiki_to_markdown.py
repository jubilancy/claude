#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "requests",
#     "beautifulsoup4",
#     "markdownify>=1.2.0",
#     "pyyaml",
# ]
# ///
"""
wiki_to_markdown.py — pull full Wikimedia articles into clean, frontmatter-rich
Obsidian-safe markdown files.

What it does:
- Reads a list of wiki URLs from urls.txt (one per line, # comments ok)
- Fetches each article from the wiki it actually lives on (en.wikipedia.org,
  en.wikibooks.org, en.wikisource.org, etc.) via action=parse, which returns
  every section, and un-collapses MediaWiki collapsible boxes so nothing hidden
  behind a click-to-expand toggle is lost.
- Skips files that already exist BEFORE making any network request. The check looks in
  subfolders too, so it still works after sort_markdown.py has sorted the corpus.
- Skips Special: pages up front (they are generated, not real articles).
- Retries on 429/503, honoring the Retry-After header when present.
- Converts to Markdown with markdownify, with frontmatter (title, description,
  source, categories, tags, retrieved date, word count) and Obsidian footnotes.
- Keeps every image as a markdown image link to the file on upload.wikimedia.org /
  thumb.wikimedia.org (hotlinked, nothing is downloaded), like a web clipper does:
  also images inside infobox/table cells, headings, links and lists.
- Category: pages (Commons or any wiki) are read from the full rendered page, because
  the article API leaves out what makes a category page useful: the "Media in
  category" gallery (thumbnail + file link + size), sub-categories, pages in the
  category and the category list. Follows "next page" so categories with more than
  200 entries are complete (capped at MAX_CATEGORY_PAGES pages, with a warning).
- Files from non-English-Wikipedia wikis get a suffix so they don't overwrite
  each other, e.g. "Literature (wikibooks).md".
- Writes results-log-{timestamp}.txt in the current folder every run, with
  separate lists for written, skipped, and errors, plus warnings.

Usage:
    uv run scripts/wikimedia/wiki_to_markdown.py                  # reads ./urls.txt, writes ./corpus/
    uv run scripts/wikimedia/wiki_to_markdown.py --input other.txt --output out_dir
    uv run scripts/wikimedia/wiki_to_markdown.py --force          # re-download even if file exists

Log line for Obsidian:
    uv run scripts/wikimedia/wiki_to_markdown.py  # pulls full wiki articles from urls.txt into
    frontmatter-rich markdown files in corpus/, skips existing files and Special:
    pages, retries on rate limits, writes results-log-{timestamp}.txt each run
"""

import argparse
import glob
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import requests
import yaml
from bs4 import BeautifulSoup, NavigableString
from markdownify import MarkdownConverter

KEEP_NAVBOXES = True  # set False to drop navbox tables at the bottom of articles

USER_AGENT = "wiki-corpus-builder/1.0 (personal markdown archive; contact via GitHub)"
REQUEST_DELAY_SECONDS = 1.0  # polite pause after each URL that hit the network
MAX_RETRIES = 5  # retries on 429/503 before giving up on a request
RETRY_BASE_SECONDS = 5.0  # first backoff wait; doubles each retry
RETRY_MAX_WAIT_SECONDS = 120.0  # cap on any single wait
MAX_CATEGORY_PAGES = 50  # "next page" fetches per category page (200 entries each)


class SkipUrl(Exception):
    """Raised for URLs that should be skipped on purpose (not errors)."""


# --------------------------------------------------------------------------
# HTTP helper with retry
# --------------------------------------------------------------------------

def get_with_retry(url: str, *, params=None, timeout: int = 30, max_retries: int = MAX_RETRIES):
    """GET with retry on 429/503. Honors a numeric Retry-After header."""
    delay = RETRY_BASE_SECONDS
    for attempt in range(max_retries + 1):
        resp = requests.get(
            url, params=params, headers={"User-Agent": USER_AGENT}, timeout=timeout
        )
        if resp.status_code in (429, 503) and attempt < max_retries:
            retry_after = resp.headers.get("Retry-After", "")
            wait = float(retry_after) if retry_after.isdigit() else delay
            wait = min(wait, RETRY_MAX_WAIT_SECONDS)
            print(f"  HTTP {resp.status_code}, waiting {wait:.0f}s (retry {attempt + 1}/{max_retries})")
            time.sleep(wait)
            delay *= 2
            continue
        resp.raise_for_status()
        return resp


# --------------------------------------------------------------------------
# URL parsing / API helpers
# --------------------------------------------------------------------------

def parse_wiki_url(url: str):
    """Extract (host, title) from a wiki article URL."""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower().replace(".m.", ".")  # en.m.wikipedia.org -> en.wikipedia.org

    path = parsed.path
    title = None
    if "/wiki/" in path:
        title = path.split("/wiki/", 1)[1]
    else:
        qs = parse_qs(parsed.query)
        if "title" in qs:
            title = qs["title"][0]

    if not host or not title:
        raise ValueError(f"Could not extract host and article title from URL: {url}")

    title = unquote(title).replace("_", " ")
    return host, title


def check_not_special(title: str) -> None:
    if re.match(r"^special:", title, re.I):
        raise SkipUrl("Special: page (generated by MediaWiki, not a real article)")


def file_suffix(host: str) -> str:
    """'' for en.wikipedia.org; otherwise ' (wikibooks)' or ' (de.wikipedia)'."""
    parts = host.split(".")
    if len(parts) < 3:
        return f" ({host})"
    lang, project = parts[0], parts[1]
    if lang == "en" and project == "wikipedia":
        return ""
    if lang == "en":
        return f" ({project})"
    return f" ({lang}.{project})"


def fetch_full_html(host: str, title: str):
    """
    Fetch the FULL parsed article HTML via action=parse on the article's own wiki.
    Returns (html, categories, display_title).
    """
    api_url = f"https://{host}/w/api.php"
    params = {
        "action": "parse",
        "page": title,
        "prop": "text|categories|displaytitle",
        "format": "json",
        "formatversion": "2",
        "redirects": "1",
    }
    resp = get_with_retry(api_url, params=params, timeout=30)
    data = resp.json()

    if "error" in data:
        raise RuntimeError(f"Wiki API error for '{title}' on {host}: {data['error']}")

    parse_data = data["parse"]
    html = parse_data["text"]
    categories = [c["category"].replace("_", " ") for c in parse_data.get("categories", [])]
    display_title = parse_data.get("displaytitle", title)
    display_title = BeautifulSoup(display_title, "html.parser").get_text()

    return html, categories, display_title


def is_category(title: str) -> bool:
    return bool(re.match(r"^category:", title, re.I))


NEXT_PREV = re.compile(r"^\s*\(?\s*(previous|next)\s+(page|\d+)\s*\)?\s*$", re.I)


def fetch_category_html(host: str, title: str):
    """
    Full rendered HTML of a Category: page: the description (#mw-content-text, which
    holds the media gallery, sub-categories and pages lists) plus the category links
    (#catlinks). The article API (action=parse) leaves the member lists out.
    Follows "next page" links and merges the extra entries into the first page.
    Returns (html, pages_fetched, truncated).
    """
    base = f"https://{host}"
    url = f"{base}/wiki/{quote(title.replace(' ', '_'), safe=':/()_,-')}"
    first = BeautifulSoup(get_with_retry(url, timeout=30).text, "html.parser")
    content = first.select_one("#mw-content-text")
    if content is None:
        raise RuntimeError(f"could not find the page content for '{title}' on {host}")
    catlinks = first.select_one("#catlinks")

    def next_href(soup):
        for a in soup.select("#mw-content-text a"):
            if re.fullmatch(r"next (page|\d+)", a.get_text(strip=True), re.I) and a.get("href"):
                return urljoin(url, a["href"])
        return None

    pages, truncated = 1, False
    href = next_href(first)
    while href:
        if pages >= MAX_CATEGORY_PAGES:
            truncated = True
            break
        time.sleep(REQUEST_DELAY_SECONDS)
        nxt = BeautifulSoup(get_with_retry(href, timeout=30).text, "html.parser")
        pages += 1
        for box_id in ("mw-category-media", "mw-subcategories", "mw-pages"):
            mine, theirs = content.select_one(f"#{box_id}"), nxt.select_one(f"#{box_id}")
            if mine is None or theirs is None:
                continue
            gal_mine, gal_theirs = mine.select_one("ul.gallery"), theirs.select_one("ul.gallery")
            if gal_mine is not None and gal_theirs is not None:
                for li in gal_theirs.find_all("li", recursive=False):
                    gal_mine.append(li)
            else:
                cat_mine, cat_theirs = mine.select_one(".mw-category"), theirs.select_one(".mw-category")
                if cat_mine is not None and cat_theirs is not None:
                    for child in list(cat_theirs.children):
                        cat_mine.append(child)
        href = next_href(nxt)

    # the "(previous page) (next page)" navigation no longer applies to the merged lists
    nav_token = re.compile(r"(previous|next)\s+(page|\d+)", re.I)
    nav_parents = []
    for a in content.find_all("a"):
        if nav_token.fullmatch(a.get_text(strip=True)):
            nav_parents.append(a.parent)
            a.unwrap()
    nav_parent_text = re.compile(r"\(\s*(previous|next)\s+(page|\d+)\s*\)", re.I)
    for parent in {id(x): x for x in nav_parents if x is not None}.values():
        parent.smooth()
        for node in list(parent.find_all(string=True, recursive=False)):
            cleaned = nav_parent_text.sub("", str(node))
            if cleaned != str(node):
                node.replace_with(cleaned)

    if pages > 1:  # "The following 200 files are in this category, out of 210 total." -> all of them are here now
        gallery = content.select_one("#mw-category-media ul.gallery")
        if gallery is not None:
            for p in content.select("#mw-category-media p"):
                m = re.match(r"^The following (\d+) files are in this category, out of (\d+) total\.?$", p.get_text(strip=True))
                if m:
                    shown = len(gallery.find_all("li", recursive=False))
                    p.string = f"The following {shown} files are in this category, out of {m.group(2)} total."

    html = str(content) + (str(catlinks) if catlinks is not None else "")
    return html, pages, truncated


def fetch_description(host: str, title: str):
    """
    Short description via the REST summary endpoint (frontmatter only, never body).
    Returns (description, ok). ok is False if the lookup failed for a reason other
    than the page simply having no summary (404), so the log can flag it.
    """
    rest_url = f"https://{host}/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}"
    try:
        resp = get_with_retry(rest_url, timeout=15, max_retries=2)
        data = resp.json()
        return (data.get("description") or data.get("extract", "")[:200]), True
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return "", True
        return "", False
    except (requests.RequestException, ValueError):
        return "", False


# --------------------------------------------------------------------------
# HTML cleanup — uncollapse everything, strip chrome, keep real content
# --------------------------------------------------------------------------

def uncollapse_and_clean(html: str, base_url: str, keep_navboxes: bool = True):
    soup = BeautifulSoup(html, "html.parser")

    # 1. Un-collapse every MediaWiki collapsible box so hidden content survives.
    for el in soup.find_all(class_=re.compile(r"\bmw-collapsible\b|\bcollapsible\b")):
        classes = el.get("class", [])
        el["class"] = [
            c for c in classes
            if c not in ("mw-collapsed", "collapsed", "mw-collapsible", "collapsible")
        ]
        style = el.get("style", "")
        if style:
            style = re.sub(r"display\s*:\s*none\s*;?", "", style, flags=re.I)
            el["style"] = style

    for el in soup.find_all(class_=re.compile(r"mw-collapsible-content")):
        style = el.get("style", "")
        style = re.sub(r"display\s*:\s*none\s*;?", "", style, flags=re.I)
        el["style"] = style

    # 1b. Remove elements the wiki itself hides (inline display:none): Wikidata
    # label dumps, print-only helpers. Collapsible boxes were un-hidden above.
    for el in soup.find_all(style=re.compile(r"display\s*:\s*none", re.I)):
        el.decompose()

    # 1c. Page-footer leftovers of a full rendered page: the print-only "Retrieved from" line
    # and the CentralAutoLogin tracking pixel.
    for el in soup.find_all(class_="printfooter"):
        el.decompose()
    for el in soup.find_all("img", src=re.compile(r"Special:CentralAutoLogin")):
        el.decompose()

    # 2. Remove edit-section links ("[edit]").
    for el in soup.find_all("span", class_="mw-editsection"):
        el.decompose()

    # 3. Remove reference-list backlink caret artifacts.
    for el in soup.find_all("a", class_="mw-cite-backlink"):
        el.decompose()

    # 4. Drop pure-chrome elements.
    for el in soup.find_all(id="toc"):
        el.decompose()
    for el in soup.find_all("span", class_="mw-headline-anchor"):
        el.decompose()

    # 5. Optionally drop navboxes.
    if not keep_navboxes:
        for el in soup.find_all("table", class_=re.compile(r"navbox")):
            el.decompose()

    # 6. Resolve every image src to an absolute URL (src, data-src, srcset).
    for img in soup.find_all("img"):
        for attr in ("src", "data-src"):
            val = img.get(attr)
            if val and val.startswith("//"):
                img[attr] = "https:" + val
            elif val and val.startswith("/"):
                img[attr] = base_url + val
        srcset = img.get("srcset")
        if srcset:
            fixed_parts = []
            for part in srcset.split(","):
                part = part.strip()
                if part.startswith("//"):
                    part = "https:" + part
                elif part.startswith("/"):
                    part = base_url + part
                fixed_parts.append(part)
            img["srcset"] = ", ".join(fixed_parts)

    # 7. Convert inline citation markers into Obsidian footnote syntax.
    footnotes = convert_citations_to_footnotes(soup)

    return soup, footnotes


def convert_citations_to_footnotes(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """
    Replace each inline citation marker with "[^N]" and pull the matching
    reference-list entry text so it can be appended as "[^N]: text".
    Returns an ordered list of (number, text) pairs.
    """
    footnotes: list[tuple[str, str]] = []
    seen_numbers: set[str] = set()

    note_text_by_id: dict[str, str] = {}
    for li in soup.find_all("li", id=re.compile(r"^cite_note-")):
        text = li.get_text(" ", strip=True)
        text = re.sub(r"^\^\s*", "", text)
        note_text_by_id[li["id"]] = text

    for sup in soup.find_all("sup", class_="reference"):
        link = sup.find("a", href=re.compile(r"^#cite_note-"))
        if not link:
            continue
        note_id = link["href"].lstrip("#")
        marker_text = link.get_text(strip=True)
        num_match = re.search(r"\d+", marker_text)
        number = num_match.group(0) if num_match else str(len(footnotes) + 1)

        if number not in seen_numbers:
            seen_numbers.add(number)
            footnotes.append((number, note_text_by_id.get(note_id, "")))

        sup.replace_with(NavigableString(f"[^{number}]"))

    for el in soup.find_all("ol", class_="references"):
        el.decompose()

    return footnotes


# --------------------------------------------------------------------------
# Markdown conversion
# --------------------------------------------------------------------------

class WikiMarkdownConverter(MarkdownConverter):
    """Tuned markdownify converter for wiki article bodies."""

    def __init__(self, base_url: str, **options):
        self.base_url = base_url  # e.g. https://en.wikibooks.org
        super().__init__(**options)

    def convert_sup(self, el, text, **kwargs):
        return f"{text}" if text else ""

    def convert_span(self, el, text, **kwargs):
        return text

    def convert_a(self, el, text, **kwargs):
        href = el.get("href", "")
        if href.startswith("//"):
            el["href"] = "https:" + href
        elif href.startswith("/"):
            el["href"] = self.base_url + href
        return super().convert_a(el, text, **kwargs)

    def convert_img(self, el, text, **kwargs):
        """Always keep the image as ![alt](url). markdownify's default replaces images
        by their alt text inside table cells, headings and links (so infobox portraits
        and gallery thumbnails were lost); a clipper keeps them."""
        src = el.get("src") or el.get("data-src") or ""
        if not src:
            return ""
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = self.base_url + src
        src = src.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        alt = (el.get("alt") or "").replace("[", "(").replace("]", ")").replace("\n", " ")
        return f"![{alt}]({src})"


def html_to_markdown(soup: BeautifulSoup, base_url: str, footnotes: list[tuple[str, str]] | None = None) -> str:
    converter = WikiMarkdownConverter(base_url, heading_style="ATX", bullets="-", wrap=False)
    md = converter.convert_soup(soup)

    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    md = md.strip() + "\n"

    if footnotes:
        ordered = sorted(footnotes, key=lambda pair: int(pair[0]))
        footnote_block = "\n".join(f"[^{num}]: {text}" for num, text in ordered if text)
        if footnote_block:
            md += "\n" + footnote_block + "\n"

    return md


# --------------------------------------------------------------------------
# Frontmatter engine
# --------------------------------------------------------------------------

STOP_CATEGORY_PATTERNS = [
    r"^Articles ",
    r"^All articles ",
    r"^CS1 ",
    r"^Webarchive template",
    r"^Pages using",
    r"^Wikipedia articles",
    r"^Use \w+ dates",
    r"^Use \w+ English",
    r"^Short description",
    r"^All stub articles",
    r" stubs$",
    r"^Commons category",
    r"^Wikidata",
    r"^Good articles$",
    r"^Featured articles$",
    r"^Articles with",
    r"^Vague or ambiguous",
]


def filter_categories(categories: list[str]) -> list[str]:
    """Drop housekeeping/maintenance categories, keep substantive ones."""
    keep = []
    for cat in categories:
        if any(re.search(pat, cat, re.I) for pat in STOP_CATEGORY_PATTERNS):
            continue
        keep.append(cat)
    return keep


def slugify_tag(category: str) -> str:
    tag = category.lower()
    tag = re.sub(r"[^\w\s-]", "", tag)
    tag = re.sub(r"[\s_-]+", "-", tag).strip("-")
    return tag


def build_tags(categories: list[str], max_tags: int = 12) -> list[str]:
    tags = [slugify_tag(c) for c in categories]
    tags = [t for t in tags if t]
    seen = set()
    unique = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique[:max_tags]


def sentence_case(title: str) -> str:
    """Force the first character uppercase; leave the rest as the wiki returned it."""
    if not title:
        return title
    return title[0].upper() + title[1:]


def obsidian_safe_filename(title: str, max_len: int = 180) -> str:
    """Make a filename safe across Obsidian/macOS/Windows filesystems."""
    name = sentence_case(title)
    name = unicodedata.normalize("NFC", name)

    replacements = {
        "/": "-", "\\": "-", ":": " - ", "*": "", "?": "",
        '"': "'", "<": "(", ">": ")", "|": "-",
        "#": "", "^": "", "[": "(", "]": ")",
    }
    for bad, good in replacements.items():
        name = name.replace(bad, good)

    name = re.sub(r"\s+", " ", name).strip()
    name = name.rstrip(". ")

    if not name:
        name = "untitled"

    if len(name) > max_len:
        name = name[:max_len].rstrip()

    return name


def yaml_frontmatter(meta: dict) -> str:
    dumped = yaml.dump(
        meta,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=1000,
    )
    return f"---\n{dumped}---\n\n"


# --------------------------------------------------------------------------
# Results log
# --------------------------------------------------------------------------

def write_results_log(log_path: Path, meta: dict, written, skipped_exists, skipped_special, errors, warnings) -> None:
    lines = [
        "wiki_to_markdown results log",
        f"Run started : {meta['started']}",
        f"Input file  : {meta['input']}",
        f"Output dir  : {meta['output']}",
        f"Force mode  : {meta['force']}",
        f"URLs in file: {meta['total']}",
        f"Processed   : {meta['processed']}" + ("  (run was interrupted)" if meta["interrupted"] else ""),
        "",
        "SUMMARY",
        f"  Written (new files)        : {len(written)}",
        f"  Skipped (file exists)      : {len(skipped_exists)}",
        f"  Skipped (Special: pages)   : {len(skipped_special)}",
        f"  Errors                     : {len(errors)}",
        f"  Warnings                   : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {url}\n    -> {fname}  ({detail})" for url, fname, detail in written] or ["  (none)"]

    lines += ["", f"SUCCESSFUL: SKIPPED, FILE ALREADY EXISTS ({len(skipped_exists)})"]
    lines += [f"  {url}\n    -> {fname}" for url, fname in skipped_exists] or ["  (none)"]

    lines += ["", f"SKIPPED ON PURPOSE: SPECIAL PAGES ({len(skipped_special)})"]
    lines += [f"  {url}" for url in skipped_special] or ["  (none)"]

    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {url}\n    {err}" for url, err in errors] or ["  (none)"]

    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {url}\n    {msg}" for url, msg in warnings] or ["  (none)"]

    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


# --------------------------------------------------------------------------
# Main pipeline
# --------------------------------------------------------------------------

def find_existing(output_dir: Path, filename: str):
    """Path of `filename` anywhere under output_dir (sort_markdown.py may have moved it into a subfolder), else None."""
    direct = output_dir / filename
    if direct.exists():
        return direct
    if not output_dir.exists():
        return None
    return next(output_dir.rglob(glob.escape(filename)), None)


def process_url(url: str, output_dir: Path, force: bool = False):
    """
    Returns a dict:
      status   : "written" or "exists"
      filename : output file name
      detail   : short text for the log
      fetched  : True if the network was used (controls the polite delay)
      warnings : list of warning strings
    Raises SkipUrl for Special: pages; any other exception is an error.
    """
    host, title = parse_wiki_url(url)
    check_not_special(title)

    suffix = file_suffix(host)
    base_url = f"https://{host}"

    # Cheap pre-check from the URL's own title: skip before any network call.
    guess_name = obsidian_safe_filename(title) + suffix + ".md"
    if not force and find_existing(output_dir, guess_name):
        print(f"skip (exists): {guess_name}")
        return {"status": "exists", "filename": guess_name, "detail": "", "fetched": False, "warnings": []}

    html, raw_categories, display_title = fetch_full_html(host, title)
    cat_pages, cat_truncated = 0, False
    if is_category(title):
        html, cat_pages, cat_truncated = fetch_category_html(host, title)

    filename = obsidian_safe_filename(display_title) + suffix + ".md"
    existing = find_existing(output_dir, filename)
    out_path = existing or (output_dir / filename)  # --force overwrites in place, even inside a sorted subfolder

    # Second check: the real title can differ from the URL title (redirects, casing).
    if existing and not force:
        print(f"skip (exists): {filename}")
        return {"status": "exists", "filename": filename, "detail": "", "fetched": True, "warnings": []}

    warnings = []
    if cat_truncated:
        warnings.append(f"category has more than {MAX_CATEGORY_PAGES} pages of entries; stopped at the cap, so the lists are incomplete")
    description, desc_ok = fetch_description(host, title)
    if not desc_ok:
        warnings.append("description lookup failed (rate limit or network); description left blank")

    soup, footnotes = uncollapse_and_clean(html, base_url, keep_navboxes=KEEP_NAVBOXES)
    body_md = html_to_markdown(soup, base_url, footnotes)

    categories = filter_categories(raw_categories)
    tags = build_tags(categories)
    word_count = len(re.findall(r"\w+", body_md))
    if word_count == 0:
        warnings.append("0 words in body; file is effectively empty")

    canonical_url = f"https://{host}/wiki/{title.replace(' ', '_')}"

    meta = {
        "title": sentence_case(display_title),
        "description": description or "",
        "source": canonical_url,
        "categories": categories,
        "tags": tags,
        "retrieved": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "word_count": word_count,
    }

    content = yaml_frontmatter(meta) + f"# {sentence_case(display_title)}\n\n" + body_md

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    n_images = len(re.findall(r"!\[[^\]]*\]\(", body_md))
    detail = f"{word_count} words, {len(categories)} categories, {n_images} images" + (f", {cat_pages} category page(s)" if cat_pages else "")
    print(f"wrote: {filename}  ({detail})")
    return {"status": "written", "filename": filename, "detail": detail, "fetched": True, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description="Pull full wiki articles into frontmatter-rich markdown.")
    parser.add_argument("--input", default="urls.txt", help="Path to file of wiki URLs (default: urls.txt)")
    parser.add_argument("--output", default="corpus", help="Output directory (default: corpus)")
    parser.add_argument("--force", action="store_true", help="Re-download and overwrite existing files")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_dir = Path(args.output)

    if not input_path.exists():
        print(f"Input file not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    urls = [
        line.strip()
        for line in input_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    if not urls:
        print("No URLs found in input file.", file=sys.stderr)
        sys.exit(1)

    started = datetime.now()
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")

    written, skipped_exists, skipped_special, errors, warnings = [], [], [], [], []
    processed = 0
    interrupted = False

    print(f"Processing {len(urls)} URL(s) -> {output_dir}/\n")

    try:
        for i, url in enumerate(urls, 1):
            print(f"[{i}/{len(urls)}] {url}")
            fetched = True
            try:
                result = process_url(url, output_dir, force=args.force)
                fetched = result["fetched"]
                if result["status"] == "written":
                    written.append((url, result["filename"], result["detail"]))
                else:
                    skipped_exists.append((url, result["filename"]))
                for w in result["warnings"]:
                    warnings.append((url, w))
            except SkipUrl as e:
                print(f"  skip: {e}")
                skipped_special.append(url)
                fetched = False
            except Exception as e:
                print(f"  ERROR: {e}", file=sys.stderr)
                errors.append((url, str(e)))
            processed = i
            if fetched and i < len(urls):
                time.sleep(REQUEST_DELAY_SECONDS)
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted. Writing results log for what was processed so far.")
    finally:
        write_results_log(
            log_path,
            {
                "started": started.strftime("%Y-%m-%d %H:%M:%S"),
                "input": str(input_path),
                "output": str(output_dir),
                "force": args.force,
                "total": len(urls),
                "processed": processed,
                "interrupted": interrupted,
            },
            written, skipped_exists, skipped_special, errors, warnings,
        )

    print(
        f"\nDone: {len(written)} written, {len(skipped_exists)} already existed, "
        f"{len(skipped_special)} special pages skipped, {len(errors)} failed."
    )
    print(f"Results log: {log_path}")
    if errors:
        print("\nFailed URLs:")
        for url, err in errors:
            print(f"  - {url}\n    {err}")


if __name__ == "__main__":
    main()
