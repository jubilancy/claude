"""
merge_image_sheets.py - put every row of eliana's 10 image spreadsheets in one filterable tab

Reads .xlsx exports of the 10 Google Sheets and writes one .xlsx with a single
tab, all-images. Every non-empty source row is kept, including repeats and
leftover header rows. Same-meaning columns share one column. When a cell needed
unpacking (markdown, a link with no https:), the untouched cell is kept in an
original_* column. Filter columns come first: source sheet and tab, row type,
image type, collection, site, file type, copies, century, year.

The run fails its own check if any source value is missing from its new row.
Each run writes results-log-{YYYY-MM-DD_HHMMSS}.txt to the current folder.

Usage:
    uv run --with openpyxl scripts/sheets/merge_image_sheets.py <folder of .xlsx> <output.xlsx>

commons-names-not-found.txt, next to this script, lists Wikimedia file names that
Commons did not know on 2026-12-26 (quotation marks were lost before they reached
the sheet). Those rows are kept and get a line in the note column.

The .xlsx files must be named after the sheets (IMAGE-DATABASE.xlsx, ...).
"""
import collections
import datetime as dt
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

COLS = """row_id source_sheet source_tab source_row row_type image_type collection site file_type copies
century year title creator image_url link credit category genre tags description alt_text file_name book page date
note item_id book_author creator_url collection_url tag_url manifest_url scan timestamp md5 file_size object_key wiki_project
format format_url dimensions courtesy item_count all_time_views avg_rating reviews list_number story source_file
source_page excluded reason original_title original_creator original_image original_link original_collection
original_credit other""".split()

NOT_FOUND = Path(__file__).with_name("commons-names-not-found.txt")
ORDER = ["IMAGE-DATABASE", "awesome media", "MediaWiki API", "are.na uploader", "Loc.gov JSON API",
         "PENGUIN (and Pelican) SPECIALS", "archive.org", "Fairy tales TOC spreadsheet",
         "Fairy Tales from Hans Christian Andersen - Illustrations", "NGA ID spreadsheet"]

REDIRECT = "https://commons.wikimedia.org/wiki/Special:Redirect/file/"
SITES = {"i.pinimg.com": "Pinterest", "www.pinterest.com": "Pinterest", "gutenberg.net.au": "Project Gutenberg Australia",
         "tile.loc.gov": "Library of Congress", "data.labs.loc.gov": "Library of Congress",
         "blob.gifcities.org": "GifCities", "media.tenor.com": "Tenor", "cdn.cosmos.so": "Cosmos",
         "mdl.artvee.com": "Artvee", "cdn.posteritati.com": "Posteritati", "raw.githubusercontent.com": "GitHub",
         "images.rawpixel.com": "Rawpixel", "pdr-assets.b-cdn.net": "Public Domain Review",
         "images.pdimagearchive.org": "Public Domain Image Archive", "pngsgg.fra1.digitaloceanspaces.com": "PNGs.gg",
         "live.staticflickr.com": "Flickr", "drive.google.com": "Google Drive", "docs.google.com": "Google Drive",
         "api.nga.gov": "National Gallery of Art",
         "assets-cdn.vam.ac.uk": "Victoria and Albert Museum", "digital.library.illinois.edu": "University of Illinois Library"}
SITE_ENDS = {"gutenberg.org": "Project Gutenberg", "wikimedia.org": "Wikimedia Commons", "archive.org": "Internet Archive",
             "sourcelibrary.org": "Source Library", "vexels.com": "Vexels", "vecteezy.com": "Vecteezy", "artvee.com": "Artvee",
             "unsplash.com": "Unsplash", "arthistoryproject.com": "Obelisk Art History", "exclassics.com": "Ex-Classics",
             "sevenroads.org": "Seven Roads", "nga.gov": "National Gallery of Art", "vam.ac.uk": "Victoria and Albert Museum",
             "penguinfirsteditions.com": "Penguin First Editions", "publicdomainreview.org": "Public Domain Review",
             "superstock.com": "SuperStock", "loc.gov": "Library of Congress"}
COLL_TYPES = {"Book Promo Posters": "Poster", "Lobby Cards - Posteritati Movie Poster Gallery": "Movie poster or lobby card",
              "2560 public domain artworks": "Artwork", "Cosmos Explore": "Mixed", "stars png design": "Clip art or PNG",
              "Chromolithographs": "Print", "gifcities": "GIF", "linux-gifs": "GIF", "Postcards": "Postcard",
              "Books by Pyle, Howard": "Book cover", "Phenakistiscope": "Optical toy (phenakistiscope)",
              "medieval-manuscript-assets": "Manuscript art", "Arthurian legends in art": "Artwork"}


def text(v):
    return "" if v is None else str(v).strip()


def plain(v):
    """1899.0 -> 1899; strings and dates stay as they are."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v.strip() if isinstance(v, str) else v


def is_url(s):
    return bool(re.match(r"(https?:)?//", s))


def commons_page(url):
    """File page for a Commons Special:Redirect link."""
    i = url.find("Special:Redirect/file/")
    return "https://commons.wikimedia.org/wiki/File:" + url[i + 22:] if i > 0 else ""


def commons_image(raw):
    """A working Commons image link. Ten cells lost everything up to the opening quote mark of the file name."""
    if not raw.startswith("https://"):
        raw = REDIRECT + '"' + raw.rstrip('"').replace('""', '"', 1)
    head, name = raw[:len(REDIRECT)], raw[len(REDIRECT):]
    return head + name.replace("?", "%3F").replace('"', "%22")


def put(row, col, value):
    value = plain(value)
    if value in (None, ""):
        return
    if row.get(col) not in (None, "", value):
        value = f"{row[col]} | {value}"
    row[col] = value


# ---- one reader per tab layout: cells -> dict -------------------------------------------------

def image_database(c, L, n, tab):
    r, v = {}, [text(x) for x in c] + [""] * 6
    if v[0] in ("image", "url", "image_url"):
        return header_row(c)
    img, title, author, coll, url, credit = v[:6]
    put(r, "image_url", img)
    put(r, "title", c[1])
    same = author == url == credit          # rows 11020+ repeat one "source" cell three times
    md = re.fullmatch(r"\[([^\]]*)\]\((.+?)\)\.?", author)
    if same:
        if md or not is_url(url):
            m = re.search(r"\((https?://.+?)\)\.?$", url)
            if m:
                r["link"], r["original_link"] = m[1], url
            elif re.match(r"[\w.-]+\.org/", url):
                r["link"], r["original_link"] = "https://" + url, url
            else:
                r["credit"] = url
        else:
            r["link"] = url
    else:
        if md:
            r["creator"], r["creator_url"], r["original_creator"] = md[1], md[2], author
        else:
            put(r, "creator", author)
        put(r, "link", url)
        put(r, "credit", credit)
    if coll.startswith("the-art-of-book-covers"):
        r["collection"], r["original_collection"] = "the-art-of-book-covers, 1820-to-1914", coll
        r["image_type"] = "Book cover"
    else:
        r["collection"] = coll
        r["image_type"] = COLL_TYPES.get(coll) or ("Avatar or logo" if "member" in coll else
                                                   "Clip art or PNG" if "vecteezy" in coll else "Book illustration")
    if not r.get("link") and commons_page(img):
        r["link"] = commons_page(img)
    return r


def image_database_hi(c, L, n, tab):
    v = [text(x) for x in c]
    if n == 1:
        return {"note": v[0], "row_type": "Text only"}
    if v[0] == "Collection":
        return header_row(c)
    return {"collection": v[0], "title": v[1], "creator": v[2], "year": plain(c[3]), "credit": v[4],
            "link": L[1], "creator_url": L[2], "image_type": "Artwork"}


def awesome_mediawiki(c, L, n, tab):
    raw = text(c[0])
    r = {"collection": "mediawiki", "image_type": "Mixed"}
    if raw == REDIRECT + "title":
        r["original_image"], r["row_type"] = raw, "Leftover header"
        return r
    r["image_url"] = commons_image(raw)
    if r["image_url"] != raw:
        r["original_image"] = raw
    r["link"] = commons_page(r["image_url"])
    return r


def mediawiki_api(c, L, n, tab):
    page, thumb = text(c[1]), text(c[2])
    return {"file_name": text(c[0]), "link": "https:" + page, "original_link": page, "image_url": "https:" + thumb,
            "original_image": thumb, "wiki_project": text(c[3]), "collection": "MediaWiki API", "image_type": "Mixed"}


def arena(c, L, n, tab):
    v = [text(x) for x in c]
    if v[0] in ("image_url", "cover"):
        return header_row(c)
    coll = v[6]
    r = {"image_url": v[0], "title": plain(c[1]), "description": v[2], "link": v[3], "credit": v[4], "alt_text": v[5],
         "collection": coll}
    r["image_type"] = {"illustrations-index": "Book illustration", "Medieval PNG": "Clip art or PNG",
                       "new-unsplash-gallery": "Photo", "Public Domain Image Archive shop": "Artwork"}.get(coll, "Mixed")
    if v[0].startswith("ytdl:"):
        r["image_url"], r["original_image"], r["image_type"] = v[0][5:], v[0], "Video"
    if not r["link"]:
        m = re.search(r"\[source\]\((https?://[^)\s]+)\)", v[2])
        if m:
            r["link"] = m[1]
    return r


def loc(c, L, n, tab):
    raw = text(c[5])
    r = {"file_name": text(c[1]), "link": text(c[2]), "md5": text(c[3]), "file_size": plain(c[4]),
         "image_url": "https://" + raw, "original_image": raw, "object_key": raw,
         "collection": "Library of Congress free-to-use", "image_type": "Mixed"}
    del r["object_key"]                      # same value as original_image
    put(r, "other", c[0])                    # names of the five columns, listed downwards
    return r


def next_image(url):
    q = parse_qs(urlsplit(url).query).get("url")
    return quote(q[0], safe=":/%?=&,()!'~*;@+$") if "/_next/image" in url and q else url


def penguin(c, L, n, tab):
    v = [text(x) for x in c] + [""] * 4
    a, b, coll, d = v[:4]
    if a == "William-Blake" or coll == "collection":
        return header_row(c)
    if "digital.library.illinois.edu" in b:
        return {"collection": a, "link": b, "row_type": "Collection link", "image_type": "Mixed"}
    r = {"collection": coll}
    if not a and not b:
        r["row_type"] = "Text only"
        return r
    r["original_title"] = a
    put(r, "original_image", b)
    if a.startswith("Series No."):
        bold = re.findall(r"([^:*<>]+?)\s*: \*\*(.+?)\*\*", a.replace("  <br>", "<br>"))
        f = {k.strip().replace("<br>", "").strip(): t for k, t in bold}
        m = re.search(r"\*\*(THIS NUMBER.+?)\*\*", a)
        r["title"] = f.get("Title") or (m[1] if m else "")
        r["item_id"] = f.get("Series No.", "")
        for k in ("Author", "Authors", "AuthorS", "Written and drawn", "Edited", "Edited by", "Editor", "Editors",
                  "Compiled by", "Compiled and Drawn", "Compiledr", "Adapted and abridged", "Report"):
            if f.get(k):
                r["creator"] = re.sub(r"^by ", "", f[k])
                break
        r["date"] = f.get("Date Published", "")
        r["image_type"] = "Book cover"
        put(r, "link", d)
    else:
        m = re.search(r"\[(.+)\]\((https?://\S+)\)\s*$", a)
        if m and not a.startswith("!"):
            r["title"], r["link"] = m[1], m[2]
        r["image_type"] = "Artwork" if coll == "William-Blake" else "Book cover"
    m = re.search(r"!\[[^\]]*\]\((https?://[^)\s]+(?:\([^)]*\)[^)\s]*)*)", b)
    if m and not m[1].endswith("/.jpg"):
        r["image_url"] = next_image(m[1])
    elif not r.get("link"):
        r["row_type"] = "Text only"
    return r


def by_header(mapping, **fixed):
    def read(c, L, n, tab):
        r = dict(fixed)
        for i, col in enumerate(mapping):
            if i < len(c):
                put(r, col, c[i])
        r.setdefault("collection", tab)
        if tab in ("Related Collections", "Collections - Artvee", "V&A Themes") or (
                tab == "Manifest Destiny and the West" and r.get("link")):
            r["row_type"] = "Collection link"
        if tab.startswith("literature"):
            r["collection"] = "literature (Internet Archive)"
        return r
    return read


def ia_sheet2(c, L, n, tab):
    v = [text(x) for x in c]
    r = {"tags": re.sub(r"^Topics: ", "", v[0]), "tag_url": L[0], "collection_url": L[1], "link": L[3],
         "collection": "literature (Internet Archive)", "image_type": "Mixed", "original_title": v[4],
         "category": re.sub(r"^Collections: ", "", v[1])}
    m = re.search(r"\[(.+)\]\(", v[4])
    r["title"] = m[1] if m else v[4]
    m = re.search(r"views: ([\d,]+)", v[5])
    if m:
        r["all_time_views"] = int(m[1].replace(",", ""))
    r["original_collection"] = " | ".join(x for x in (v[0], v[1], v[5]) if x)
    r["original_link"] = " | ".join(x for x in (v[2], v[3]) if x)
    return r


def fairy_toc(c, L, n, tab):
    r = by_header("timestamp category genre tags title page link image_url note book creator _ill year item_id scan "
                  "manifest_url".split(), image_type="Book illustration")(c, L, n, tab)
    ill = r.pop("_ill", "")
    r["book_author"], r["creator"] = r.get("creator", ""), ill or r.get("creator", "")
    r["collection"] = r.get("book", tab)
    return r


def fairy_exclusions(c, L, n, tab):
    r = by_header("timestamp category genre tags book item_id link excluded reason".split())(c, L, n, tab)
    r["collection"], r["row_type"] = r.get("book", tab), "Exclusion note"
    return r


def andersen(c, L, n, tab):
    v = [text(x) for x in c]
    if n < 4:
        return {"note": v[0], "link": L[0], "row_type": "Text only", "collection": "Fairy tales from Hans Christian Andersen"}
    return {"title": v[0], "story": v[1], "page": v[2], "book": v[3], "link": L[3], "creator": v[4],
            "collection": "Fairy tales from Hans Christian Andersen", "image_type": "Book illustration"}


def nga(c, L, n, tab):
    return {"list_number": plain(c[0]), "item_id": plain(c[1]), "title": text(c[2]), "image_url": text(c[3]),
            "collection": "NGA ID spreadsheet", "image_type": "Artwork"}


def header_row(c):
    return {"row_type": "Leftover header", "other": " | ".join(text(x) for x in c if text(x))}


LIT = "item_id title link image_url creator date all_time_views avg_rating reviews tags category description".split()
LITL = ("item_id title link image_url creator creator_url date all_time_views avg_rating reviews tags category "
        "collection_url description").split()
# (sheet, tab): (reader, last row of the tab's own header)
TABS = {
    ("IMAGE-DATABASE", "DATA"): (image_database, 1),
    ("IMAGE-DATABASE", "-"): (image_database, 1),
    ("IMAGE-DATABASE", "hi"): (image_database_hi, 0),
    ("awesome media", "`"): (None, 1),
    ("awesome media", "new"): (by_header("source_file file_name collection title tags description creator image_url link "
                                         "source_page note".split(), image_type="Mixed"), 1),
    ("awesome media", "mediawiki"): (awesome_mediawiki, 0),
    ("MediaWiki API", "`"): (mediawiki_api, 1),
    ("are.na uploader", "arena"): (arena, 1),
    ("Loc.gov JSON API", "Sheet1"): (loc, 1),
    ("PENGUIN (and Pelican) SPECIALS", "hi"): (penguin, 0),
    ("PENGUIN (and Pelican) SPECIALS", "Sheet5"): (penguin, 0),
    ("archive.org", "literature"): (by_header(LIT, image_type="Mixed"), 1),
    ("archive.org", "literature_links"): (by_header(LITL, image_type="Mixed"), 1),
    ("archive.org", "Sheet2"): (ia_sheet2, 0),
    ("archive.org", "Emblems & the Great Work"): (by_header("title creator year link image_url".split(), image_type="Artwork"), 1),
    ("archive.org", "Related Collections"): (by_header("title format format_url tags tag_url link image_url".split(), image_type="Mixed"), 1),
    ("archive.org", "Gallery of Book Trade Labels"): (by_header("category title dimensions date courtesy link image_url".split(), image_type="Book trade label"), 1),
    ("archive.org", "EXCLUSIONS"): (None, 1),
    ("archive.org", "Collections - Artvee"): (by_header("title item_count link image_url".split(), image_type="Mixed"), 1),
    ("archive.org", "Manifest Destiny and the West"): (by_header("category title link image_url".split(), image_type="Artwork"), 1),
    ("archive.org", "V&A Themes"): (by_header("list_number category title link image_url".split(), image_type="Mixed"), 1),
    ("Fairy tales TOC spreadsheet", "Illustrations"): (fairy_toc, 1),
    ("Fairy tales TOC spreadsheet", "Exclusions"): (fairy_exclusions, 1),
    ("Fairy Tales from Hans Christian Andersen - Illustrations", "Sheet1"): (andersen, 0),
    ("NGA ID spreadsheet", "Untitled"): (nga, 1),
}


# ---- filter columns ---------------------------------------------------------------------------

def host_name(url):
    host = urlsplit(url).netloc.lower()
    if host in SITES:
        return SITES[host]
    for end, name in SITE_ENDS.items():
        if host == end or host.endswith("." + end):
            return name
    return host.removeprefix("www.")


def file_name(url):
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1]) if url else ""


def file_type(r):
    url = text(r.get("image_url"))
    if url.startswith("data:"):
        return "svg"
    if not url:
        return ""
    m = re.search(r"\.(jpe?g|png|gif|tiff?|webp|svg|xcf|bmp|avif|jp2|pdf|djvu|m3u8|mp4)$", file_name(url).strip('"'), re.I)
    if m:
        return {"jpeg": "jpg", "tiff": "tif"}.get(m[1].lower(), m[1].lower())
    q = parse_qs(urlsplit(url).query)
    return (q.get("format") or q.get("fm") or [""])[0]


def find_year(r):
    if isinstance(r.get("year"), int):
        return r["year"]
    if isinstance(r.get("date"), dt.datetime):
        return r["date"].year
    if isinstance(r.get("date"), int):
        return r["date"]
    m = re.search(r"(?<!-)-(\d{3,4})-(?:trivium|obelisk)", text(r.get("image_url")))     # arthistoryproject.com file names
    if m:
        # an ancient year in a file name may be BC, so it is left out
        return int(m[1]) if int(m[1]) <= 2026 and "/ancient-" not in r["image_url"] else None
    for s in (text(r.get("date")), text(r.get("title")), text(r.get("file_name"))):
        if is_url(s):
            continue
        s = re.sub(r"\d{3,4}\??\s*[-–—/]\s*(?:c\.?|ca\.?)?\s*\d{2,4}", " ", s.replace("_", " "))   # ranges, life dates
        for m in re.finditer(r"(?<![\w.#])(?:c\.?|ca\.?)?(1[4-9]\d\d|20[0-2]\d)(?![\w]|\.\d|,\d)"
                             r"(?!\s+(?:\w+\s+){0,2}(?:broadway|street|avenue|st\.|ave\.?|boulevard|road)\b)", s, re.I):
            before = s[:m.start()].lower()
            if int(m[1]) <= 2026 and not re.search(r"(img|dsc|no\.?|page|p\.|plate|fol\.?|ms\.?|item|nr\.?|lot|#)\s*$", before):
                return int(m[1])
    return None


# First match wins; only used on collections the source sheets did not describe.
WORDS = [("Stereoscopic photo", r"stereoscop|stereograph|stereo view"),
         ("Poster", r"\bposter|\baffiche|\bplakat"),
         ("Postcard", r"post ?card|carte postale"),
         ("Book cover", r"\bcover\b|couverture|dust jacket"),
         ("Map", r"\bmaps?\b|\bcarte de\b|\batlas\b"),
         ("Manuscript art", r"\bfolio\b|manuscript|book of hours|shahnama"),
         ("Book illustration", r"illust|frontispiece|\bpage \d|\(page|\bseite \d|\bplate \d|\bvignette|woodcut|engraving"
                               r"|\b(?:roux|benett|riou|férat|neuville|montaut)\b"),
         ("Portrait", r"portrait")]


def type_from_words(r):
    s = (text(r.get("title")) + " " + text(r.get("file_name"))).replace("_", " ").lower()
    return next((name for name, rx in WORDS if re.search(rx, s)), "Mixed or not known")


def century(y):
    n = (y - 1) // 100 + 1
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd', 21: 'st'}.get(n, 'th')} century"


def copy_key(r):
    for url in (text(r.get("image_url")), text(r.get("link"))):
        if not url:
            continue
        p = urlsplit(url)
        if p.netloc == "drive.google.com":                   # one PDF linked from every picture in it
            return None
        if p.netloc.endswith("wikimedia.org") and ("/file/" in url or "File:" in url or "/commons/" in url):
            name = url.split("/file/")[-1] if "/file/" in url else url.split("File:")[-1] if "File:" in url else (
                p.path.split("/")[-2] if "/thumb/" in url else p.path.split("/")[-1])
            return "commons:" + unquote(name.split("?")[0]).replace(" ", "_")
        if p.netloc == "i.pinimg.com":
            return "pin:" + p.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        m = re.match(r"/(?:services/img|details)/([^/]+)/?$", p.path)
        if p.netloc == "archive.org" and m:
            return "ia:" + m[1]
        keep = "" if p.netloc in ("images.unsplash.com", "images.sourcelibrary.org") else p.query
        return p.netloc.removeprefix("www.") + unquote(p.path) + keep + p.fragment
    return None


def finish(rows):
    keys = [None if r.get("row_type") in ("Leftover header", "Exclusion note", "Text only") else copy_key(r) for r in rows]
    n, seen = collections.Counter(k for k in keys if k), set()
    dead = set(NOT_FOUND.read_text(encoding="utf-8").splitlines()) if NOT_FOUND.exists() else set()
    for i, (r, k) in enumerate(zip(rows, keys), 1):
        r["row_id"] = i
        r.setdefault("row_type", "Image" if r.get("image_url") else "Link, no image" if r.get("link") else "Text only")
        if r.get("image_url") and not r.get("file_name"):
            name = file_name(r["image_url"])
            if "Special:Redirect/file/" in r["image_url"]:
                name = unquote(r["image_url"].split("Special:Redirect/file/")[1])
            if not r["image_url"].startswith("data:"):
                r["file_name"] = name
        if r["source_tab"] == "mediawiki" and r.get("file_name") in dead:
            put(r, "note", "Link does not open: the file name lost its quotation marks or its end in the source sheet")
        r["file_type"] = file_type(r)
        r["site"] = host_name(text(r.get("image_url"))) or host_name(text(r.get("link")))
        if text(r.get("image_url")).startswith("data:"):
            r["row_type"], r["image_type"] = "Website icon, not a picture", "Website icon"
        elif r.get("image_type") == "Mixed":
            r["image_type"] = type_from_words(r)
        r["copies"] = "Only copy" if not k or n[k] == 1 else "Repeat" if k in seen else "First copy"
        seen.add(k)
        if r["row_type"] not in ("Leftover header", "Exclusion note", "Text only"):
            y = find_year(r)
            if y:
                r["year"], r["century"] = y, century(y)


def missing_values(r, cells):
    have = {text(v) for v in r.values()}
    blob = " | ".join(have)
    return [text(plain(c)) for c in cells if text(c) and text(plain(c)) not in have and text(plain(c)) not in blob]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, out, start = Path(sys.argv[1]), Path(sys.argv[2]), dt.datetime.now()
    rows, tabs, empty, lost, errors, total = [], [], [], [], [], 0
    for sheet in ORDER:
        wb = openpyxl.load_workbook(src / f"{sheet}.xlsx", data_only=True)
        for ws in wb:
            tab, count, kept = ws.title, 0, 0
            reader, head = TABS.get((sheet, tab), (None, 0))
            for cells in ws.iter_rows():
                vals = [c.value for c in cells]
                if not any(text(v) for v in vals):
                    continue
                count += 1
                n = cells[0].row
                if n <= head:
                    continue
                total += 1
                links = [(c.hyperlink.target or "") + ("#" + c.hyperlink.location if c.hyperlink.location else "")
                         if c.hyperlink else "" for c in cells]
                try:
                    if reader is None:
                        raise ValueError("no reader for this tab")
                    r = {k: v for k, v in reader(vals, links, n, tab).items() if v not in (None, "")}
                except Exception as e:                       # one bad row never stops the run
                    errors.append((f"{sheet} / {tab} / row {n}", repr(e)))
                    r = {"other": " | ".join(text(v) for v in vals if text(v))}
                for v in missing_values(r, vals):
                    lost.append((f"{sheet} / {tab} / row {n}", v[:200]))
                r.update(source_sheet=sheet, source_tab=tab, source_row=n)
                rows.append(r)
                kept += 1
            (tabs if kept else empty).append((f"{sheet} / {tab}", f"{kept} rows" if kept else
                                              "only a header row" if count else "empty tab"))
    finish(rows)
    unknown = {k for r in rows for k in r} - set(COLS)
    if unknown:
        sys.exit(f"columns not in COLS: {unknown}")
    used = [c for c in COLS if any(r.get(c) not in (None, "") for r in rows)]

    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("all-images")
    wide = dict(title=320, description=280, image_url=260, link=260, collection=240, source_sheet=170, creator=180)
    for i, c in enumerate(used, 1):
        ws.column_dimensions[get_column_letter(i)].width = wide.get(c, 120) / 7
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(used))}{len(rows) + 1}"
    filters = set(COLS[:12])
    head = []
    for c in used:
        cell = WriteOnlyCell(ws, c)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3864" if c in filters else "595959")
        head.append(cell)
    ws.append(head)
    clip = Alignment(wrap_text=False, vertical="top")
    for r in rows:
        line = []
        for c in used:
            v = r.get(c)
            if v in (None, ""):
                line.append(None)
                continue
            cell = WriteOnlyCell(ws, v)
            if isinstance(v, str):
                cell.data_type = "s"                         # never a formula
            elif isinstance(v, dt.datetime):
                cell.number_format = "yyyy-mm-dd hh:mm" if c == "timestamp" else "yyyy-mm-dd"
            cell.alignment = clip
            line.append(cell)
        ws.append(line)
    wb.save(out)

    end = dt.datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    L = [f"Run started : {start:%Y-%m-%d %H:%M:%S}", f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
         f"Input       : {src}", f"Output      : {out}", "", "SUMMARY", f"  Source rows      : {total}",
         f"  Rows written     : {len(rows)}", "  Already done     : 0", f"  Tabs with no rows: {len(empty)}",
         f"  Values not found : {len(lost)}", f"  Errors           : {len(errors)}", f"  Columns          : {len(used)}"]
    for c in COLS[1:3] + COLS[4:11]:
        L += ["", f"COUNT BY {c}"] + [f"  {n:6} {k or '(blank)'}" for k, n in
                                      collections.Counter(text(r.get(c)) for r in rows).most_common(80)]
    for name, items in (("SUCCESSFUL: TABS WRITTEN", tabs), ("SKIPPED ON PURPOSE: TABS WITH NO ROWS", empty),
                        ("ERRORS", errors), ("WARNINGS: SOURCE VALUE NOT IN THE NEW ROW", lost)):
        L += ["", f"{name} ({len(items)})"] + ([f"{a}\n    {b}" for a, b in items] or ["(none)"])
    log.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L[:13]))
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
