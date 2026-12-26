# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
commons_search.py - Search any Wikimedia wiki, or look up page URLs from urls.txt, and save JSON/CSV/Markdown.

What it does:
- Search mode: runs search queries (Commons, Wikipedia, Wikiquote, Wiktionary, ...) and saves
  every hit with metadata and intro summaries.
- URL mode: reads urls.txt (one per line, # comments ok) and looks each page up directly,
  with no search. Accepts /wiki/Title and /w/index.php?title=Title URLs on any Wikimedia
  wiki (mobile hosts too; redirects are followed). Special: pages and non-Wikimedia URLs
  are skipped on purpose.
- urls.txt may mix both: lines starting with http are looked up as pages, any other line
  is run as a search query.
- On Commons, File: and Category: pages have no intro extract; their description is read from the
  {{en|...}} language template in the wikitext (--lang picks another language).
- Per-query files go to the output folder; URL lookups go to urls.json/.csv/.md; when both
  kinds are present, all.json/.csv/.md has everything.
- One bad URL or query never stops the run.
- Writes results-log-{timestamp}.txt in the current folder every run, listing what was
  written, skipped on purpose and failed, plus warnings. The path is printed at the end.

Edit QUERIES below, put lines in urls.txt, or pass items on the command line:
Usage:
    uv run scripts/wikimedia/commons_search.py                      # reads ./urls.txt if present, else QUERIES
    uv run scripts/wikimedia/commons_search.py --urls links.txt     # read a specific file
    uv run scripts/wikimedia/commons_search.py "https://en.wikipedia.org/wiki/Aleister_Crowley"
    uv run scripts/wikimedia/commons_search.py "Occult" "Tarot" --wiki commons --ns 14 6 --max 200
    uv run scripts/wikimedia/commons_search.py "Aleister Crowley" --wiki en.wikipedia.org
    uv run scripts/wikimedia/commons_search.py "magic" --wiki en.wikiquote.org
    WIKI_CONTACT="https://example.org" uv run scripts/wikimedia/commons_search.py   # contact for the User-Agent
"""

import argparse
import csv
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# ----------------------------------------------------------------------------
# EDIT THESE
# ----------------------------------------------------------------------------
# Each entry is either a plain search string or a dict that overrides defaults:
#   {"search": "Tarot", "wiki": "commons", "namespaces": [6], "max_results": 100}
#   {"search": "Aleister Crowley", "wiki": "en.wikipedia.org"}
QUERIES = [
    "Occult",
    # "Alchemy",
    # {"search": "Tarot", "namespaces": [14, 6]},
    # {"search": "Aleister Crowley", "wiki": "en.wikipedia.org"},
    # {"search": "magic", "wiki": "en.wikiquote.org"},
]

WIKI = "commons"         # default wiki: a shortcut below or a full domain
# Namespaces used when a query doesn't set its own. Wikis not listed use [0].
DEFAULT_NAMESPACES = {"commons.wikimedia.org": [14]}   # 14 = Category, 6 = File, 0 = main
MAX_RESULTS = 500        # per query
OUTPUT_DIR = "commons_out"
REST_FALLBACK = True     # use the REST summary when the Action API gives no extract
CONTACT = os.environ.get("WIKI_CONTACT", "https://eliana.lol")   # goes in the User-Agent so Wikimedia can reach you (env WIKI_CONTACT overrides)
DESC_LANG = "en"         # language of the {{en|...}} description templates read on Commons (override: --lang)
URLS_FILE = "urls.txt"   # read automatically when present (see --urls)
DELAY = 0.5              # seconds between requests (requests are serial on purpose)

WIKI_SHORTCUTS = {
    "commons": "commons.wikimedia.org",
    "meta": "meta.wikimedia.org",
    "wikidata": "www.wikidata.org",
    "mediawiki": "www.mediawiki.org",
    "wikipedia": "en.wikipedia.org",
    "wikiquote": "en.wikiquote.org",
    "wiktionary": "en.wiktionary.org",
    "wikisource": "en.wikisource.org",
    "wikibooks": "en.wikibooks.org",
    "wikivoyage": "en.wikivoyage.org",
}
# ----------------------------------------------------------------------------

USER_AGENT = f"WikiSearchScript/1.1 ({CONTACT}) urllib/python"
BATCH = 20               # extracts are capped at 20 pages per request


def resolve_wiki(name: str) -> str:
    name = name.strip().lower().removeprefix("https://").removeprefix("http://").rstrip("/")
    if name in WIKI_SHORTCUTS:
        return WIKI_SHORTCUTS[name]
    if "." in name:
        return name
    raise SystemExit(f"error: unknown wiki '{name}'. Use a full domain like en.wikipedia.org or one of: "
                     + ", ".join(WIKI_SHORTCUTS))


def get_json(url: str, params: dict | None = None) -> dict:
    """GET a URL and return parsed JSON, retrying on 429/5xx with backoff."""
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            time.sleep(DELAY)
            return data
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                wait = int(e.headers.get("Retry-After", 2 ** (attempt + 1)))
                print(f"  HTTP {e.code}, retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except urllib.error.URLError:
            if attempt < 4:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def action(wiki: str, params: dict) -> dict:
    base = {"action": "query", "format": "json", "formatversion": "2", "maxlag": "5"}
    data = get_json(f"https://{wiki}/w/api.php", {**base, **params})
    for w in data.get("warnings", {}).values():
        print(f"  API warning: {w.get('warnings', w)}", file=sys.stderr)
    if "error" in data:
        raise RuntimeError(f"API error: {data['error']}")
    return data


def clean(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def search(wiki: str, term: str, namespaces: list[int], max_results: int) -> list[dict]:
    """Page through list=search (following `continue`) and return raw hits."""
    hits: list[dict] = []
    cont: dict = {}
    while len(hits) < max_results:
        data = action(wiki, {
            "list": "search",
            "srsearch": term,
            "srnamespace": "|".join(map(str, namespaces)),
            "srlimit": min(50, max_results - len(hits)),
            "srprop": "snippet|timestamp|wordcount|size",
            **cont,
        })
        hits.extend(data.get("query", {}).get("search", []))
        cont = data.get("continue", {})
        if not cont:
            break
    return hits


def enrich(wiki: str, titles: list[str]) -> tuple[dict[str, dict], dict[str, str]]:
    """Fetch page info, category counts, extracts and last revision for titles.

    Returns (pages by final title, aliases mapping each requested title to its
    normalised/redirect-resolved title)."""
    pages: dict[str, dict] = {}
    norm: dict[str, str] = {}
    redir: dict[str, str] = {}
    for i in range(0, len(titles), BATCH):
        chunk = titles[i:i + BATCH]
        cont: dict = {}
        while True:
            data = action(wiki, {
                "titles": "|".join(chunk),
                "prop": "info|categoryinfo|pageprops|revisions|extracts",
                "inprop": "url",
                "redirects": "1",
                "rvprop": "timestamp|user|comment",
                "exintro": "1",
                "explaintext": "1",
                "exlimit": "max",
                "ppprop": "wikibase_item|wikibase-shortdesc",
                **cont,
            })
            q = data.get("query", {})
            norm.update({n["from"]: n["to"] for n in q.get("normalized", [])})
            redir.update({r["from"]: r["to"] for r in q.get("redirects", [])})
            for p in q.get("pages", []):
                if p.get("missing"):
                    continue
                pages.setdefault(p["title"], {}).update(
                    {k: v for k, v in p.items() if v not in (None, "")}
                )
            cont = data.get("continue", {})
            if not cont:
                break
        print(f"  enriched {min(i + BATCH, len(titles))}/{len(titles)}", file=sys.stderr)
    aliases = {}
    for t in titles:
        n = norm.get(t, t)
        aliases[t] = redir.get(n, n)
    return pages, aliases


def _template_body(text: str, start: int) -> str:
    """Return the text of the {{...}} template whose '{{' sits at `start` (balanced braces)."""
    depth, i = 0, start
    while i < len(text) - 1:
        two = text[i:i + 2]
        if two == "{{":
            depth += 1
            i += 2
        elif two == "}}":
            depth -= 1
            i += 2
            if depth == 0:
                return text[start + 2:i - 2]
        else:
            i += 1
    return text[start + 2:]


def _strip_wikitext(t: str) -> str:
    t = re.sub(r"<ref[^>]*?/>|<ref[^>]*?>.*?</ref>", "", t, flags=re.S)
    t = re.sub(r"\{\{[^{}]*\}\}", "", t)                                       # nested templates
    t = re.sub(r"\[\[(?::?[a-z\-]{2,12}:)?([^\]|]*)(?:\|([^\]]*))?\]\]",       # [[:en:X|y]] -> y
               lambda m: m.group(2) or m.group(1), t)
    t = re.sub(r"\[https?://\S+ ([^\]]+)\]", r"\1", t)                         # [url label] -> label
    t = t.replace("'" * 3, "").replace("'" * 2, "")
    return re.sub(r"\s+", " ", t).strip()


def lang_description(wikitext: str, lang: str) -> str:
    """Pull the first {{lang|...}} description template (e.g. {{en|...}}) out of Commons wikitext."""
    m = re.search(r"\{\{\s*" + re.escape(lang) + r"\s*\|", wikitext, flags=re.I)
    if not m:
        return ""
    body = _template_body(wikitext, m.start())
    body = body.split("|", 1)[1] if "|" in body else ""
    body = re.sub(r"^\s*1\s*=", "", body)
    return _strip_wikitext(body)


def add_template_descriptions(wiki: str, pages: dict[str, dict], lang: str) -> None:
    """Commons has no intro extract for File:/Category: pages; their description lives in
    {{en|...}} language templates in the wikitext. Fill `extract` from there when it is empty."""
    if not wiki.endswith("commons.wikimedia.org"):
        return
    need = [t for t, p in pages.items() if not (p.get("extract") or "").strip() and p.get("ns") in (6, 14)]
    for i in range(0, len(need), 10):
        chunk = need[i:i + 10]
        data = action(wiki, {"titles": "|".join(chunk), "prop": "revisions", "rvprop": "content", "rvslots": "main"})
        for p in data.get("query", {}).get("pages", []):
            rev = (p.get("revisions") or [{}])[0]
            text = rev.get("slots", {}).get("main", {}).get("content", "")
            desc = lang_description(text, lang)
            if desc and p["title"] in pages:
                pages[p["title"]]["extract"] = desc
                pages[p["title"]]["_source"] = f"commons-{lang}-template"


def rest_summary(wiki: str, title: str) -> str:
    try:
        url = f"https://{wiki}/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_"), safe="")
        return (get_json(url).get("extract") or "").strip()
    except Exception:
        return ""


def build_rows(wiki: str, query: str, hits: list[dict], pages: dict[str, dict]) -> list[dict]:
    rows = []
    for h in hits:
        p = pages.get(h["title"], {})
        ci = p.get("categoryinfo", {})
        rev = (p.get("revisions") or [{}])[0]
        pp = p.get("pageprops", {})
        summary, source = (p.get("extract") or "").strip(), p.get("_source", "action-api-extract")
        if not summary and REST_FALLBACK:
            summary, source = rest_summary(wiki, h["title"]), "rest-summary"
        if not summary:
            source = ""
        rows.append({
            "wiki": wiki,
            "query": query,
            "title": h["title"],
            "url": p.get("fullurl", ""),
            "pageid": h.get("pageid"),
            "namespace": h.get("ns"),
            "summary": summary,
            "summary_source": source,
            "short_description": pp.get("wikibase-shortdesc", ""),
            "wikidata_item": pp.get("wikibase_item", ""),
            "members_total": ci.get("size"),
            "members_pages": ci.get("pages"),
            "members_files": ci.get("files"),
            "members_subcats": ci.get("subcats"),
            "last_edit": rev.get("timestamp", ""),
            "last_editor": rev.get("user", ""),
            "last_edit_comment": rev.get("comment", ""),
            "page_length": p.get("length"),
            "search_wordcount": h.get("wordcount"),
            "search_size": h.get("size"),
            "search_timestamp": h.get("timestamp", ""),
            "snippet": clean(h.get("snippet", "")),
        })
    return rows


def to_markdown(rows: list[dict], heading: str) -> str:
    out = [f"# {heading}", ""]
    for r in rows:
        title = f"[{r['title']}]({r['url']})" if r["url"] else r["title"]
        out.append(f"## {title}")
        facts = [f"wiki: [{r['wiki']}](https://{r['wiki']})"]
        if r["members_total"] is not None:
            facts.append(
                f"members: {r['members_total']} "
                f"({r['members_pages']} pages, {r['members_subcats']} subcats, {r['members_files']} files)"
            )
        if r["wikidata_item"]:
            facts.append(f"wikidata: [{r['wikidata_item']}](https://www.wikidata.org/wiki/{r['wikidata_item']})")
        if r["last_edit"]:
            facts.append(f"last edit: {r['last_edit']} by {r['last_editor']}")
        if r["short_description"]:
            facts.append(f"short description: {r['short_description']}")
        out += [f"- {f}" for f in facts]
        if r["summary"]:
            out += ["", "> " + r["summary"].replace("\n", "\n> ")]
        elif r["snippet"]:
            out += ["", f"_snippet:_ {r['snippet']}"]
        out.append("")
    return "\n".join(out)


def write_outputs(rows: list[dict], stem: Path, heading: str) -> None:
    stem.with_suffix(".json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    with stem.with_suffix(".csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["query"])
        w.writeheader()
        w.writerows(rows)
    stem.with_suffix(".md").write_text(to_markdown(rows, heading), encoding="utf-8")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "query"


WIKI_DOMAINS = ("wikipedia.org", "wikimedia.org", "wikiquote.org", "wiktionary.org", "wikisource.org",
                "wikibooks.org", "wikivoyage.org", "wikinews.org", "wikiversity.org", "wikidata.org",
                "mediawiki.org")


class SkipItem(Exception):
    """Raised for input lines that are skipped on purpose (not errors)."""


def parse_page_url(raw: str) -> tuple[str, str]:
    """Return (wiki domain, page title) for a Wikimedia page URL."""
    u = urllib.parse.urlparse(raw.strip())
    host = (u.hostname or "").lower().replace(".m.", ".", 1)
    if not host.endswith(WIKI_DOMAINS):
        raise SkipItem("not a Wikimedia URL")
    if u.path.startswith("/wiki/"):
        title = urllib.parse.unquote(u.path[len("/wiki/"):])
    else:
        title = urllib.parse.parse_qs(u.query).get("title", [""])[0]
    title = title.replace("_", " ").strip()
    if not title:
        raise SkipItem("no page title in URL (only /wiki/Title and index.php?title=Title are supported)")
    if title.split(":", 1)[0].lower() == "special":
        raise SkipItem("Special: pages are not looked up")
    return host, title


def read_items(path: Path) -> list[str]:
    """Lines of a urls file: blanks and # comments dropped, duplicates removed."""
    lines = [l.strip() for l in path.read_text(encoding="utf-8-sig").splitlines()]
    return list(dict.fromkeys(l for l in lines if l and not l.startswith("#")))


def is_url(item) -> bool:
    return isinstance(item, str) and item.lower().startswith(("http://", "https://"))


def write_results_log(log_path: Path, meta: dict, written, skipped_exists, skipped_other, errors, warnings) -> None:
    lines = [
        "commons_search results log",
        f"Run started : {meta['started']}",
        f"Run finished: {meta['finished']} (duration {meta['duration']})",
        f"Input       : {meta['input']}",
        f"Output dir  : {meta['output']}",
        "",
        "SUMMARY",
        f"  Total input lines                     : {meta['total']}",
        f"  Done this run (written)               : {len(written)}",
        f"  Already done (skipped, in output)     : {len(skipped_exists)}",
        f"  Skipped on purpose                    : {len(skipped_other)}",
        f"  Errors                                : {len(errors)}",
        f"  Warnings                              : {len(warnings)}",
        "",
        f"SUCCESSFUL: WRITTEN ({len(written)})",
    ]
    lines += [f"  {item}\n    {detail}" for item, detail in written] or ["  (none)"]
    lines += ["", f"SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT ({len(skipped_exists)})",
              "  (none)  (this script rewrites its output files each run, so nothing is skipped as already done)"]
    lines += ["", f"SKIPPED ON PURPOSE: NOT A WIKIMEDIA PAGE URL / SPECIAL PAGE ({len(skipped_other)})"]
    lines += [f"  {item}\n    {why}" for item, why in skipped_other] or ["  (none)"]
    lines += ["", f"ERRORS ({len(errors)})"]
    lines += [f"  {item}\n    {err}" for item, err in errors] or ["  (none)"]
    lines += ["", f"WARNINGS ({len(warnings)})"]
    lines += [f"  {item}\n    {msg}" for item, msg in warnings] or ["  (none)"]
    lines.append("")
    log_path.write_text("\n".join(lines), encoding="utf-8")


def lookup_urls(urls: list[str], out_rows: list[dict], written, skipped_other, errors, warnings) -> None:
    """Look up page URLs directly (no search), batching titles per wiki."""
    by_wiki: dict[str, list[tuple[str, str]]] = {}
    for raw in urls:
        try:
            wiki, title = parse_page_url(raw)
        except SkipItem as e:
            skipped_other.append((raw, str(e)))
            continue
        by_wiki.setdefault(wiki, []).append((raw, title))

    for wiki, items in by_wiki.items():
        titles = list(dict.fromkeys(t for _, t in items))
        print(f"[{wiki}] looking up {len(titles)} page(s) from URLs", file=sys.stderr)
        try:
            pages, aliases = enrich(wiki, titles)
            add_template_descriptions(wiki, pages, DESC_LANG)
        except Exception as e:  # noqa: BLE001 - one wiki failing must not stop the run
            for raw, _ in items:
                errors.append((raw, f"lookup on {wiki} failed: {e}"))
            continue
        for raw, title in items:
            final = aliases.get(title, title)
            p = pages.get(final)
            if not p:
                warnings.append((raw, f"page not found on {wiki}: {final}"))
                continue
            hit = {"title": final, "pageid": p.get("pageid"), "ns": p.get("ns")}
            rows = build_rows(wiki, raw, [hit], pages)
            out_rows.extend(rows)
            note = f"-> {final}" + (f" (redirect from {title})" if final != title else "")
            written.append((raw, note))
            if not rows[0]["summary"]:
                warnings.append((raw, "no intro summary available"))


def main() -> None:
    global DESC_LANG
    ap = argparse.ArgumentParser(description="Search a Wikimedia wiki, or look up page URLs, and save JSON/CSV/Markdown.")
    ap.add_argument("queries", nargs="*", help="search terms or page URLs (overrides urls.txt and QUERIES)")
    ap.add_argument("--urls", help=f"file with one URL or search term per line (default: ./{URLS_FILE} if it exists)")
    ap.add_argument("--wiki", help="wiki shortcut or domain (overrides WIKI and per-query wiki; searches only)")
    ap.add_argument("--ns", nargs="+", type=int, help="namespaces (overrides defaults; searches only)")
    ap.add_argument("--max", type=int, help="max results per query (overrides MAX_RESULTS)")
    ap.add_argument("--out", help="output directory (overrides OUTPUT_DIR)")
    ap.add_argument("--lang", help=f"language of Commons {{{{xx|...}}}} description templates (default: {DESC_LANG})")
    args = ap.parse_args()
    DESC_LANG = args.lang or DESC_LANG

    if args.queries:
        items, input_label = list(dict.fromkeys(args.queries)), "command line"
    elif args.urls or Path(URLS_FILE).exists():
        path = Path(args.urls or URLS_FILE)
        if not path.exists():
            raise SystemExit(f"error: urls file not found: {path}")
        items, input_label = read_items(path), str(path)
    else:
        items, input_label = QUERIES, "QUERIES in script"
    if not items:
        raise SystemExit("error: nothing to do (no URLs or queries found)")

    out_dir = Path(args.out or OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    started = datetime.now()
    log_path = Path(f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt")
    written, skipped_exists, skipped_other, errors, warnings = [], [], [], [], []
    all_rows: list[dict] = []
    url_rows: list[dict] = []
    interrupted = False

    try:
        lookup_urls([i for i in items if is_url(i)], url_rows, written, skipped_other, errors, warnings)
        if url_rows:
            write_outputs(url_rows, out_dir / "urls", "Wikimedia page lookups from URLs")
        all_rows.extend(url_rows)

        queries = [i for i in items if not is_url(i)]
        for q in queries:
            spec = {"search": q} if isinstance(q, str) else dict(q)
            term = spec["search"]
            try:
                wiki = resolve_wiki(args.wiki or spec.get("wiki") or WIKI)
                ns = args.ns or spec.get("namespaces") or DEFAULT_NAMESPACES.get(wiki, [0])
                cap = args.max or spec.get("max_results") or MAX_RESULTS

                print(f"[{wiki}] '{term}': namespaces {ns}, up to {cap}", file=sys.stderr)
                hits = search(wiki, term, ns, cap)
                print(f"[{wiki}] '{term}': {len(hits)} hits", file=sys.stderr)
                pages, _ = enrich(wiki, [h["title"] for h in hits])
                add_template_descriptions(wiki, pages, DESC_LANG)
                rows = build_rows(wiki, term, hits, pages)
                if rows:
                    stem = out_dir / f"{wiki.split('.')[0]}-{wiki.split('.')[1]}-{slug(term)}"
                    write_outputs(rows, stem, f"{wiki} search: {term}")
                    written.append((term, f"{len(rows)} rows on {wiki} -> {stem.name}.json/.csv/.md"))
                else:
                    warnings.append((term, f"search returned no hits on {wiki}"))
                all_rows.extend(rows)
            except (Exception, SystemExit) as e:  # noqa: BLE001 - one bad query must not stop the run
                print(f"  ERROR for '{term}': {e}", file=sys.stderr)
                errors.append((term, str(e)))

        if url_rows and queries and all_rows:
            write_outputs(all_rows, out_dir / "all", "Wikimedia search and URL lookups: all")
        elif len(queries) > 1 and all_rows:
            write_outputs(all_rows, out_dir / "all", "Wikimedia search: all queries")
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted. Writing results log for what was processed so far.", file=sys.stderr)
    finally:
        finished = datetime.now()
        write_results_log(
            log_path,
            {"started": started.strftime("%Y-%m-%d %H:%M:%S"),
             "finished": finished.strftime("%Y-%m-%d %H:%M:%S") + ("  (interrupted)" if interrupted else ""),
             "duration": str(finished - started).split(".")[0],
             "input": input_label, "output": f"{out_dir}/", "total": len(items)},
            written, skipped_exists, skipped_other, errors, warnings,
        )

    print(f"done: {len(all_rows)} rows in {out_dir}/ ({len(written)} written, {len(skipped_other)} skipped, "
          f"{len(errors)} failed)", file=sys.stderr)
    print(f"Results log: {log_path}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
