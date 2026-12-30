# /// script
# requires-python = ">=3.10"
# dependencies = ["openpyxl>=3.1"]
# ///
"""account_for_images.py - put every image row of a project in the database or the exclusions

Takes a copy of the image database and copies of the project's other sheets, and
works out where every row belongs. Each source row ends up in exactly one place:
a new row for the database, or a row for the exclusions with the reason.
Nothing online is changed: the result is a set of .xlsx files to add to the
Google Sheet, plus a list of the database rows to delete (moved to exclusions).

What it does:
  - erotica is moved out of the database (by title, by book, and by a checked list)
  - rows of the other sheets are mapped to the database columns; columns with no
    match are kept as "name: value" in the `details` column, so nothing is lost
  - pictures that are already in the database are added and marked Repeat
  - existing exclusions and left-out lists are brought in with their own reason
  - very large collections are listed one row per album, with the photo count
  - the run stops if any source row is missing or counted twice

Usage:
    uv run scripts/sheets/account_for_images.py --work <folder> --out <folder>

The work folder holds sheets.json.gz (database rows), sheets.pkl (other sheets as
{(key, tab): rows}), bl1.json to bl3.json (album counts), gallery-list.csv, and
files.json (paths of the CSV sources). Writes results-log-{YYYY-MM-DD_HHMMSS}.txt
to the current folder on every run.
"""
import argparse, collections, csv, datetime, gzip, json, pickle, re, sys, unicodedata
from pathlib import Path
from urllib.parse import unquote

import openpyxl

NEW_COLS = ["publisher", "subjects", "thumbnail_url", "details"]
EX_COLS = ["exclusion_id", "reason_group", "reason", "database_row_id", "source_sheet", "source_tab", "source_row",
           "title", "creator", "year", "collection", "image_url", "link", "file_name", "description", "photos", "details"]

EROTIC = r"""joujou des demoiselles|^justinet|etrennes aux fout|progres du libertinage|espion libertin|anti-justine|120 journees|^sade |erotika biblion|fanny hill|justine paris|haute et puissante dame|la flagellation en russie|dom bougre|bougres au manege|poemes erotiques|bordel patriotique|les putains|belle sans chemise|messaline francaise|journee amoureuse|cadran de la volupt|diable au corps|charlot et toinette|amours du saint-pere|enfans de loyola|filles d.amour|delices de coblentz|manieres de foutre|fouterie|veillees du couvent|fouteur|lettres d.un proven|pretres trouv|neveu de l.aret|^aretin |mutzenbacher|bordels de thalie|nerciat - mon|delle puttane|amours perverses|rocco - alcibiade|^i modi|sdxl|stockings ai|lesbians mail|mistress whip|how to write a joe caption"""
NOVELS = r"""cydalise|enigme joyeuse|contes saugrenus|themidore|rimes de joie|marquis de v|vierges en fleur|pommes d.amour|sapho, domp|reve de myses|androgynes|maitresse du prince|satyricon|nouveau jeu|mome dess|nouvelles drolatiques|des vignons|toutes les femmes|honnetes femmes"""
NO_LINK = r"""des vignons|vierges en fleur|rocco - alcibiade|^monika """
SUGGESTIVE_DB = {"2481", "2482", "2593", "12563", "12628", "12667", "12691", "12713", "12733", "12745", "12755"}
SUGGESTIVE_COVERS = {24, 26, 29}
EXPLICIT_MEGA = {437, 634}
MEGA_BOOKS = ("gutenberg", "exclassics", "sourcelibrary")


def plain(s):
    s = str(s or "").replace("’", "'").replace("_", " ")
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def key(u):
    """The same picture at another size or on another link gives the same key."""
    u = unquote(str(u or "")).replace(" ", "_").strip()
    m = (re.search(r"commons\.wikimedia\.org/wiki/(?:Special:Redirect/file/|Special:FilePath/|File:)([^?]+)", u)
         or re.search(r"(?:upload|thumb)\.wikimedia\.org/wikipedia/commons/(?:thumb/)?\w/\w\w/([^/?]+)", u))
    if m:
        return "wm:" + m[1].lower()
    m = re.search(r"pinimg\.com/[^/]+/(.+)", u)
    if m:
        return "pin:" + m[1]
    m = re.search(r"staticflickr\.com/\d+/(\d+)_", u)
    if m:
        return "fl:" + m[1]
    if "tile.loc.gov" in u and "/service/pnp/" in u:
        path = u.split("#")[0].split("?")[0].split("/service/pnp/")[1].lower()
        return "loc:" + path.split("/")[0] + "/" + re.sub(r"(_\d+x?\d*px)?[a-z]?(\.[a-z]+)?$", "", path.split("/")[-1])
    return re.sub(r"^https?://(www\.)?", "", u).lower().rstrip("/")


def num(v):
    v = str(v or "")
    return v[:-2] if re.fullmatch(r"-?\d+\.0", v) else re.sub(r" 00:00:00$", "", v)


def year_of(*vals):
    for v in vals:
        m = re.search(r"(?<!\d)(1[0-9]\d\d|20[0-2]\d)(?!\d)", str(v or ""))
        if m:
            return m[1]
    return ""


def century(y):
    if not y:
        return ""
    c = (int(y) - 1) // 100 + 1
    return f"{c}{'th' if 10 < c < 21 else {1: 'st', 2: 'nd', 3: 'rd'}.get(c % 10, 'th')} century"


def ext(u):
    m = re.search(r"\.(jpe?g|png|gif|tiff?|webp|svg|avif)(?:$|[?#/&])", str(u).lower())
    return {"jpeg": "jpg", "tiff": "tif"}.get(m[1], m[1]) if m else ""


SITES = {"commons.wikimedia.org": "Wikimedia Commons", "upload.wikimedia.org": "Wikimedia Commons", "thumb.wikimedia.org": "Wikimedia Commons",
         "loc.gov": "Library of Congress", "pinimg.com": "Pinterest", "gutenberg.org": "Project Gutenberg", "sourcelibrary.org": "Source Library",
         "archive.org": "Internet Archive", "exclassics.com": "Ex-Classics", "cosmos.so": "Cosmos", "metmuseum.org": "The Met",
         "superstock.com": "SuperStock", "bodleian.ox.ac.uk": "Bodleian Libraries", "pdr-assets.b-cdn.net": "Public Domain Review",
         "staticflickr.com": "Flickr", "flickr.com": "Flickr", "rawpixel.com": "Rawpixel", "oup.com": "Oxford University Press",
         "uncw.edu": "people.uncw.edu", "reusableart.com": "Reusable Art", "supabase.co": "Assemblage", "istockphoto.com": "iStock"}


def site_of(*urls):
    for u in urls:
        m = re.match(r"https?://([^/]+)", str(u or ""))
        if m:
            return next((v for k, v in SITES.items() if m[1] == k or m[1].endswith("." + k) or m[1].endswith(k)), m[1].removeprefix("www."))
    return ""


def details(row, used):
    out = [f"{k}: {num(v)}" for k, v in row.items() if v not in ("", None) and k not in used]
    return "\n".join(out)[:45000]


def write_xlsx(path, header, rows):
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet(path.stem)
    ws.append(header)
    for r in rows:
        cells = []
        for h in header:
            v = r.get(h, "")
            v = openpyxl.cell.cell.ILLEGAL_CHARACTERS_RE.sub("", str(v)) if v not in ("", None) else None
            if v is not None and h in ("row_id", "exclusion_id", "database_row_id", "source_row", "photos", "year") and v.isdigit():
                v = int(v)
            elif v and v[0] in "=+-@":
                c = openpyxl.cell.WriteOnlyCell(ws, value=v)
                c.data_type = "s"
                v = c
            cells.append(v)
        ws.append(cells)
    wb.save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--chunk", type=int, default=12000, help="rows per .xlsx for the database (default 12000)")
    a = ap.parse_args()
    start = datetime.datetime.now()
    a.out.mkdir(parents=True, exist_ok=True)
    db = json.load(gzip.open(a.work / "sheets.json.gz"))["db"]
    S = pickle.load(open(a.work / "sheets.pkl", "rb"))
    files = json.loads((a.work / "files.json").read_text())
    dbcols = list(db[0]) + NEW_COLS
    checked = {r["row_id"] for r in csv.DictReader(open(a.work / "gallery-list.csv", encoding="utf-8-sig")) if r["row_id"] and not r["reason"].startswith("Suggestive")}

    excl, add, sources, warnings = [], [], [], []
    next_id = max(int(r["row_id"]) for r in db) + 1

    def table(k, t):
        rows = S[k, t]
        h = [c or f"column {i + 1}" for i, c in enumerate(rows[0])]
        return [dict(zip(h, r + [""] * (len(h) - len(r))), _row=n) for n, r in enumerate(rows[1:], 2)]

    def table_csv(p):
        return [dict(r, _row=n) for n, r in enumerate(csv.DictReader(open(p, encoding="utf-8-sig")), 2)]

    def exclude(group, reason, sheet, tab, r, used=(), **f):
        used = set(used) | {"_row"}
        e = {"exclusion_id": str(len(excl) + 1), "reason_group": group, "reason": reason, "source_sheet": sheet, "source_tab": tab,
             "source_row": str(r.get("_row", "")), **{k: num(v) for k, v in f.items()}}
        e["details"] = f.get("details", details(r, used))
        excl.append(e)

    # 1. Erotica in the database
    def verdict(r):
        t, i = plain(r["title"] or r["file_name"]), str(r["row_id"])
        if i in checked or re.search(EROTIC, t):
            return "Erotica", "Erotica: sexually explicit picture, or a picture from an erotic book"
        if re.search(NOVELS, t):
            return "Erotica", "Erotica: from an erotic or risqué novel. Judged by the title; the picture was not looked at"
        if i in SUGGESTIVE_DB:
            return "Suggestive", "Pin-up, burlesque or nude photo; moved while eliana decides"
        return None

    out_db = {str(r["row_id"]): v for r in db if (v := verdict(r))}
    bad = {}
    for r in db:
        if str(r["row_id"]) in out_db and r["image_url"]:
            bad[key(r["image_url"])] = out_db[str(r["row_id"])]
    for r in db:
        if str(r["row_id"]) not in out_db and r["image_url"] and key(r["image_url"]) in bad:
            g, why = bad[key(r["image_url"])]
            out_db[str(r["row_id"])] = (g, why + " (another copy of the same picture)")
    delete = []
    for n, r in enumerate(db, 2):
        i = str(r["row_id"])
        if i not in out_db:
            continue
        g, why = out_db[i]
        base = {k: r[k] for k in ("title", "creator", "year", "collection", "image_url", "link", "file_name", "description")}
        d = details(r, set(base) | {"row_id", "source_sheet", "source_tab", "source_row"})
        if re.search(NO_LINK, plain(r["title"] or r["file_name"])):
            base["image_url"] = base["link"] = ""
            why += ". The characters may be under 18, so the links are left out"
            d = "\n".join(x for x in d.split("\n") if "http" not in x)
        exclude(g, why, r["source_sheet"], r["source_tab"], {"_row": r["source_row"]}, database_row_id=i, details=d, **base)
        delete.append((n, i))
    n_moved = len(delete)
    sources.append(["Image database (before this change)", "", len(db), len(db) - n_moved, n_moved, "Erotica moved to the exclusions tab"])

    # 2. New rows for the database
    seen = {}
    for r in db:
        if str(r["row_id"]) not in out_db and r["image_url"]:
            seen.setdefault(key(r["image_url"]), []).append(str(r["row_id"]))
    was = {str(r["row_id"]): r["copies"] for r in db}
    relabel = set()

    def addrow(sheet, tab, r, used, row_type="Image", image_type="Mixed or not known", **f):
        nonlocal next_id
        f = {k: num(v) for k, v in f.items()}
        o = dict.fromkeys(dbcols, "")
        o.update(row_id=str(next_id), source_sheet=sheet, source_tab=tab, source_row=str(r["_row"]), row_type=row_type, image_type=image_type)
        next_id += 1
        o.update(f)
        o["site"] = o["site"] or site_of(f.get("image_url"), f.get("link"))
        o["file_type"] = o["file_type"] or ext(f.get("image_url"))
        o["century"] = o["century"] or century(o["year"])
        o["details"] = details(r, set(used) | {"_row"})
        o["copies"] = "Only copy"
        if o["image_url"]:
            k = key(o["image_url"])
            if k in seen:
                o["copies"] = "Repeat"
                first = seen[k][0]
                if was.get(first) == "Only copy":
                    relabel.add(first)
                else:
                    for x in add_index.get(first, []):
                        x["copies"] = "First copy" if x["copies"] == "Only copy" else x["copies"]
            seen.setdefault(k, []).append(o["row_id"])
        add.append(o)
        add_index[o["row_id"]] = [o]
    add_index = {}

    def dims(r):
        w, h = num(r.get("original_width") or r.get("width")), num(r.get("original_height") or r.get("height"))
        return f"{w} x {h}" if w and h else ""

    def link(i):
        return f"https://docs.google.com/spreadsheets/d/{i}/edit"

    # Collection Builder
    T = "Collection Builder-Sheets"
    rows = table("cb", "all-items")
    for r in rows:
        ox = bool(r["oup_cover"])
        img = r["object_location"] or r["oup_cover"] or r["image_small"] or r["image_thumb"]
        addrow(T, "all-items", r, ["title", "creator", "date", "description", "subject", "source", "genre", "publisher", "image_alt_text", "image_thumb", "identifier", "rights"]
               + [k for k in ("object_location", "oup_cover", "image_small") if r[k] == img],
               image_type="Book cover", collection="Oxford University Press books" if ox else r["source_tab"], title=r["title"], creator=r["creator"], year=year_of(r["date"], r["publication_date"]),
               date=r["date"] or r["publication_date"], description=r["description"], subjects=r["subject"], link=r["source"] or r["oup_link"], genre=r["genre"], publisher=r["publisher"],
               alt_text=r["image_alt_text"], image_url=img, thumbnail_url=r["image_thumb"], item_id=r["identifier"] or r["isbn"], rights=r["rights"])
    ex = table("cb", "exclusions")
    for r in ex:
        exclude("Left out earlier", r["reason"], T, "exclusions", r, ["reason", "title", "source"], title=r["title"], link=r["source"])
    sources.append([T, link("11JLjE5VFMnZ5mgG6lrwbMOrJfchxtt6RHyFbEoGmBtU"), len(rows) + len(ex), len(rows), len(ex), ""])

    # Mega-sheet
    T = "historic illustrations"
    rows = table("mega", "all-images")
    bad_n = 0
    for r in rows:
        used = ["source_file", "file_name", "collection", "title", "description", "creator", "image_url", "link", "source_page", "item_id", "page", "year", "date", "keywords", "large_image_url"]
        if r["_row"] in EXPLICIT_MEGA:
            exclude("Erotica", "Erotica: sexually explicit picture", T, "all-images", r, ["title", "description", "creator", "year", "collection", "image_url", "link", "file_name"],
                    **{k: r[k] for k in ("title", "description", "creator", "year", "collection", "image_url", "link", "file_name")})
            bad_n += 1
            continue
        book = any(b in r["image_url"] for b in MEGA_BOOKS)
        addrow(T, "all-images", r, used, image_type="Book illustration" if book else "Mixed or not known", **{k: r[k] for k in used if k not in ("keywords", "year")},
               tags=r["keywords"], year=year_of(r["year"]))
    ex = table("mega", "exclusions")
    for r in ex:
        exclude("Left out earlier", r["reason"], T, "exclusions", r, ["reason", "title", "text", "link", "author"], title=r["title"] or r["text"][:200], creator=r["author"], link=r["link"], description=r["text"])
    sources.append([T, link("1tn_JKEuSrF16D9AUf_Epi6lR4XHseMo-6uj-hGKh3U0"), len(rows) + len(ex), len(rows) - bad_n, len(ex) + bad_n, "2 explicit engravings are in the exclusions"])

    # Library of Congress covers and posters
    T = "Library of Congress covers and posters"
    rows = table("loc", "all-images")
    m = dict(subjects="subjects", thumbnail_url="thumbnail_url", link="page_url", item_id="item_id", title="title", creator="creator", date="date", image_url="image_url",
             genre="genre", medium="medium", description="summary", note="notes", rights="rights", call_number="call_number", collection="collected_from")
    for r in rows:
        poster = "poster" in r["collected_from"].lower()
        addrow(T, "all-images", r, m.values(), image_type="Poster" if poster else "Print", year=year_of(r["date"]), **{k: r[v] for k, v in m.items()})
    ex = table("loc", "exclusions")
    for r in ex:
        exclude("No picture online", r["reason"], T, "exclusions", r, ["reason", "title", "creator", "page_url", "collected_from", "summary"], title=r["title"], creator=r["creator"], year=year_of(r["date"]),
                link=r["page_url"], collection=r["collected_from"], description=r["summary"])
    lg = table("loc", "log")
    for r in lg:
        exclude("Not a picture", "Line of the collecting log", T, "log", r, ["name", "link"], title=r["name"], link=r["link"])
    sources.append([T, link("1AkAO5GhVzGG4jZei0n9N8XLZE2N2_p0vBGWa90JUiOo"), len(rows) + len(ex) + len(lg), len(rows), len(ex) + len(lg), ""])

    # Flickr albums
    T = "Flickr albums (10)"
    rows = table("flickr", "all images")
    m = dict(collection="albums", title="title", description="description", creator="creator", tags="tags", image_url="image_url", link="flickr_url", rights="license", credit="attribution",
             thumbnail_url="thumbnail_url", creator_url="creator_profile", collection_url="album_url", collection_description="album_description", item_id="photo_id")
    for r in rows:
        addrow(T, "all images", r, list(m.values()) + ["width", "height", "original_width", "original_height"], dimensions=dims(r), **{k: r[v] for k, v in m.items()})
    sources.append([T, link("154St4bdDad0eJIkarfGiy8xF8MUSgYt2d3K2QrxPg0k"), len(rows), len(rows), 0, "57 albums"])

    # Bookbindings
    T = "17th-century bookbinding (Wikimedia Commons)"
    rows = table("bind", "all images")
    m = ["source_file", "file_name", "collection", "title", "description", "creator", "image_url", "link", "source_page"]
    for r in rows:
        addrow(T, "all images", r, m, image_type="Photo", **{k: r[k] for k in m})
    sources.append([T, link("1Wq_BFhFJxJHqot9SKZEzY4Sbz_k8sZt56OLKne5jrBc"), len(rows), len(rows), 0, ""])

    # Star images: the same pictures are already in the database
    T = "star image landing pages (Vecteezy + Vexels)"
    rows, ex = table("star", "landing pages"), table("star", "left out")
    n_star = sum("vexels" in r["collection"] or "vecteezy" in r["collection"] for r in db)
    for r in rows:
        exclude("Empty row", f"The link and title cells of this row are empty in the sheet. The {n_star} star pictures from the same two sites are in the database", T, "landing pages", r, ["site"], title=r["site"])
    for r in ex:
        exclude("Left out earlier", r["reason"], T, "left out", r, ["reason", "image_url"], image_url=r["image_url"])
    sources.append([T, link("1kz_Xs5EeqiEByTN6FnJGWvmRqliz8ZlMFz1m_VQw0b0"), len(rows) + len(ex), 0, len(rows) + len(ex), "Its link cells are empty; the pictures themselves are in the database"])

    # Cutouts
    T = "tumblr: cutouts"
    rows, cats = table("cut", "cutouts"), table("cut", "categories")
    for r in rows:
        addrow(T, "cutouts", r, ["category", "title", "collection", "item_id", "image_url", "item_url"], image_type="Clip art or PNG", collection="Assemblage cutouts", source_collection=r["collection"],
               category=r["category"], title=r["title"], item_id=r["item_id"], image_url=r["image_url"], link=r["item_url"], site="Assemblage")
    for r in cats:
        addrow(T, "categories", r, ["category", "url", "cover_image_url"], row_type="Collection link", image_type="Clip art or PNG", collection="Assemblage cutouts", title=r["category"], category=r["category"],
               link=r["url"], image_url=r["cover_image_url"], site="Assemblage")
    ex, info = table("cut", "left out"), table("cut", "source info")
    for r in ex:
        exclude("Not a picture", "Text from the source file that is not a picture", T, "left out", r, ["excluded_text"], description=r["excluded_text"])
    for r in info:
        exclude("Not a picture", "Note about the source file", T, "source info", r, ["value"], description=r["value"])
    sources.append([T, link("1nCBI3j3MUHinig5OODJvu2NDXd_3Pz0WdqGn_TTltBg"), len(rows) + len(cats) + len(ex) + len(info), len(rows) + len(cats), len(ex) + len(info), ""])

    # ACE westerns and vignettes
    T = "tumblr: ACE westerns and vignettes"
    rows, v = table("ace", "ACE westerns"), table("ace", "vignettes")
    for r in rows:
        addrow(T, "ACE westerns", r, ["number", "author", "title", "cover_artist", "year", "image_url", "source_url", "note"], image_type="Book cover", collection="ACE Double Westerns", list_number=r["number"],
               book_author=r["author"], title=r["title"], creator=r["cover_artist"], year=year_of(r["year"]), image_url=r["image_url"], link=r["source_url"], note=r["note"], publisher="Ace")
    for r in v:
        addrow(T, "vignettes", r, ["category", "description", "category_url", "thumbnail_url", "image_page_url"], image_type="Clip art or PNG", collection="Borders and vignettes", title=r["category"],
               category=r["category"], description=r["description"], collection_url=r["category_url"], image_url=r["thumbnail_url"], thumbnail_url=r["thumbnail_url"], link=r["image_page_url"])
    ex, info = table("ace", "left out"), table("ace", "source info")
    for r in ex:
        exclude("Left out earlier", r["reason"], T, "left out", r, ["reason", "excluded_text"], description=r["excluded_text"])
    for r in info:
        exclude("Not a picture", "Note about the source file", T, "source info", r, ["value"], description=r["value"])
    sources.append([T, link("1CXjeOOyZ06ShK_pHPvtJCW-CSON5Clleo1Q_BgZ9i1I"), len(rows) + len(v) + len(ex) + len(info), len(rows) + len(v), len(ex) + len(info), ""])

    # Book covers
    T = "book covers"
    rows, bad_n = table("covers", "covers"), 0
    for r in rows:
        if r["_row"] in SUGGESTIVE_COVERS:
            exclude("Suggestive", "Pulp cover with a nude figure; moved while eliana decides", T, "covers", r, ["book_title", "artist", "year", "source_title", "image_url", "source_url"], title=r["book_title"],
                    creator=r["artist"], year=year_of(r["year"]), collection=r["source_title"], image_url=r["image_url"], link=r["source_url"])
            bad_n += 1
            continue
        addrow(T, "covers", r, ["book_title", "author", "artist", "publisher", "year", "image_url", "source_url", "source_title", "labels", "caption"], image_type="Book cover", collection=r["source_title"],
               title=r["book_title"], book_author=r["author"], creator=r["artist"], publisher=r["publisher"], year=year_of(r["year"]), image_url=r["image_url"], link=r["source_url"], tags=r["labels"], description=r["caption"])
    ex, info = table("covers", "left out"), table("covers", "source info")
    for r in ex:
        exclude("Left out earlier", r["reason"], T, "left out", r, ["reason", "excluded_text"], description=r["excluded_text"])
    for r in info:
        exclude("Not a picture", "Note about the source file", T, "source info", r, ["value"], description=r["value"])
    sources.append([T, link("1cNRh6LXNY8pqxDrjf7PkcjLhNKHRpjew7cLbZVVbqYM"), len(rows) + len(ex) + len(info), len(rows) - bad_n, len(ex) + len(info) + bad_n, "3 pulp covers with nude figures are in the exclusions"])

    # Rawpixel page links
    T = "rawpixel sitemaps - first and last links"
    rows, sm = table("rawpix", "png public domain"), table("rawpix", "Untitled")
    for r in rows:
        slug = unquote(r["image_page"].rstrip("/").split("/")[-1])
        addrow(T, "png public domain", r, ["image_page", "note"], row_type="Link, no image", image_type="Clip art or PNG", collection="Rawpixel public domain PNGs", title=slug.replace("-", " "), link=r["image_page"],
               note=r["note"] + "; title made from the words in the link", file_type="png")
    for r in sm:
        exclude("Not a picture", "Address of a list of links, not a picture", T, "Untitled", r, ["sitemap"], link=r["sitemap"])
    sources.append([T, link("1zyIUqdx4X4SjIhFWxAO2GnsnWGMIAhz3cX4TPIvZGi8"), len(rows) + len(sm), len(rows), len(sm), "Page links only: Rawpixel's bot check hides the picture links"])

    # CSV files that were in no sheet
    T = "source-library (file)"
    rows = table_csv(files["source_library"])
    m = dict(book="book_title", file_name="file_name", title="title", category="kind", description="description", tags="tags", image_url="image_url", link="link", page="printed_page", scan="scan_page",
             book_author="author", place="place", publisher="publisher", rights="license", collection="book_title")
    for r in rows:
        addrow(T, "source-library.csv", r, m.values(), image_type="Book illustration", year=year_of(r["year"]), **{k: r[v] for k, v in m.items()})
    ex = table_csv(files["source_library_ex"])
    for r in ex:
        exclude("Left out earlier", r["reason"], T, "source-library-exclusions.csv", r, ["reason", "title", "image_url", "link", "book_title"], title=r["title"], collection=r["book_title"], image_url=r["image_url"], link=r["link"])
    sources.append([T, "", len(rows) + len(ex), len(rows), len(ex), ""])

    T = "Historical Traditional Costumes, SuperStock (file)"
    rows = table_csv(files["superstock"])
    m = dict(item_id="sku", title="title", description="caption", date="dates_in_caption", tags="tags", source_collection="collection", credit="credit", creator="author", rights="license", image_url="image_url",
             thumbnail_url="thumbnail_url", link="link", collection="story_title", collection_url="story_url", collection_description="story_description")
    for r in rows:
        addrow(T, "207 images", r, list(m.values()) + ["width", "height"], image_type="Print", dimensions=dims(r), year=year_of(r["dates_in_caption"]), **{k: r[v] for k, v in m.items()})
    sources.append([T, "", len(rows), len(rows), 0, ""])

    T = "Zur Geschichte der Kostume (file)"
    rows = table_csv(files["kostume"])
    for r in rows:
        for half in ("top", "bottom"):
            addrow(T, "125 sheets", r, ["title", "contents_english", "artist", "tags", "book_title", "publisher", "image_top", "image_bottom", "page_top", "page_bottom", "places_and_peoples", "sheet", "notes"],
                   image_type="Book illustration", title=f"{r['title']} (sheet {r['sheet']}, {half} half)", description=r["contents_english"], creator=r["artist"], tags=r["tags"], book=r["book_title"],
                   collection="Zur Geschichte der Kostume", publisher=r["publisher"], place=r["places_and_peoples"], page=f"sheet {r['sheet']}, {half}", note=r["notes"], image_url=r[f"image_{half}"], link=r[f"page_{half}"])
    sources.append([T, "", len(rows) * 2, len(rows) * 2, 0, "125 sheets, two pictures each"])

    T = "Rawpixel first run (file)"
    rows = table_csv(files["rawpixel"])
    for r in rows:
        r = {k: v for k, v in r.items() if k != "download_url"}
        addrow(T, "rawpixel-first-run.csv", r, ["imageId", "title", "artist", "license", "description", "tags", "date", "preview_url", "url"], collection="Rawpixel first run", item_id=r["imageId"], title=r["title"],
               creator=r["artist"], rights=r["license"], description=r["description"], tags=r["tags"], date=r["date"], image_url=r["preview_url"], link=r["url"])
    sources.append([T, "", len(rows), len(rows), 0, "The timed download links are left out"])

    # Older rows removed before
    T = "Library of Congress Free to Use, older rows (file)"
    rows = table_csv(files["loc_old"])
    for r in rows:
        exclude("Repeat", "Older row with no title, replaced by the complete Free to Use rows in the database", T, "removed old rows", r,
                [k for k in ("title", "creator", "year", "collection", "image_url", "link", "file_name", "description")], **{k: r.get(k, "") for k in ("title", "creator", "year", "collection", "image_url", "link", "file_name", "description")})
    sources.append([T, "", len(rows), 0, len(rows), ""])
    sources.append(["Library of Congress Free to Use, 101 sets (file)", "", 3909, 3909, 0, "Already in the database; counted in the first line"])
    n = len(table_csv(files["hollywood"]))
    sources.append(["Vintage Hollywood Silents to Golden Age (file)", "", n, n - 8, 8, "Counted in the first line; the 8 are pin-up pictures"])

    # British Library, one row per album
    bl = [("pictures", "1wFH9pj9h_0okilAaocmdpFDs2x2AAryAiS2w9LD4XUg"), ("King's Topographical Collection", "1yijOG2EzBhmL2jhDWq5fBc-ATsqkOIKu5BWFoehFad0"), ("maps", "1JUZkSWFkFcddD7RaYqYRInZN_aKRmmuTdUaP5dq9PE4")]
    by_first = {}
    for i in (1, 2, 3):
        _, n, _, albums = json.loads((a.work / f"bl{i}.json").read_text())
        by_first[n] = albums
    for (name, sid), n in zip(bl, (25178, 49781, 53794)):
        T = f"British Library Flickr - {name}"
        for al, u, c in by_first[n]:
            exclude("Too large for this sheet", "Kept in its own Google Sheet: all the British Library photos together would not fit in this one", T, "all images", {}, title=al, creator="The British Library",
                    collection=T, link=u.split(" | ")[0] if u else "", photos=c, details=f"full list: {link(sid)}")
        got = sum(c for *_, c in by_first[n])
        if got != n:
            sys.exit(f"British Library {name}: {got} of {n} photos")
        sources.append([T, link(sid), n, 0, n, f"{len(by_first[n])} exclusion rows, one per album or group of albums; the photos column adds up to {n:,}"])

    # Checks
    for s, _, total, i, e, _ in sources:
        if total != i + e:
            sys.exit(f"{s}: {total} rows, but {i} + {e} accounted for")
    ex_rows = collections.Counter(e["source_sheet"] for e in excl)
    ad_rows = collections.Counter(r["source_sheet"] for r in add)
    for s, _, total, i, e, _ in sources[1:]:
        if s in ad_rows and ad_rows[s] != i or (s in ex_rows and not s.startswith("British") and ex_rows[s] != e):
            sys.exit(f"{s}: row lists do not match the counts")
    long = [(o["row_id"], k) for o in add for k, v in o.items() if len(str(v)) > 49000]
    warnings += [f"row {i}, {k}: over 49,000 characters" for i, k in long]

    parts = []
    for i in range(0, len(add), a.chunk):
        p = a.out / f"add{i // a.chunk + 1}.xlsx"
        write_xlsx(p, dbcols, add[i:i + a.chunk])
        parts.append(p)
    write_xlsx(a.out / "exclusions.xlsx", EX_COLS, excl)
    head = ["source", "link", "rows", "in_database", "in_exclusions", "note"]
    write_xlsx(a.out / "sources.xlsx", head, [dict(zip(head, map(str, s))) for s in sources])
    (a.out / "plan.json").write_text(json.dumps({"delete": delete, "relabel": sorted(relabel, key=int), "add": len(add), "excl": len(excl), "sources": sources, "cols": dbcols}))
    era = [e for e in excl if e["reason_group"] in ("Erotica", "Suggestive")]
    with open(a.out / "erotica-list.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["database_row_id", "source_sheet", "source_tab", "source_row", "title", "file_name", "image_url", "link", "reason_group", "reason"], extrasaction="ignore")
        w.writeheader()
        w.writerows(era)

    end = datetime.datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    L = [f"Run started : {start:%Y-%m-%d %H:%M:%S}", f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds} s)", f"Input       : {a.work}", f"Output      : {a.out}", "",
         "SUMMARY", f"  sources              : {len(sources)}", f"  rows for the database: {len(add)} ({dict(collections.Counter(r['copies'] for r in add))})", f"  rows for exclusions  : {len(excl)} ({dict(collections.Counter(e['reason_group'] for e in excl))})",
         f"  moved out of database: {n_moved}", f"  relabelled First copy: {len(relabel)}", "  errors               : 0", ""]
    L += [f"SUCCESSFUL: SOURCES ACCOUNTED FOR ({len(sources)})"] + [f"{s[0]}\n    {s[2]} rows: {s[3]} in database, {s[4]} in exclusions. {s[5]}" for s in sources]
    L += ["", f"SKIPPED ON PURPOSE: EROTICA AND SUGGESTIVE ({len(era)})"] + [f"{e['title'] or e.get('file_name')}\n    {e['reason']}" for e in era]
    L += ["", "ERRORS (0)", "(none)", "", f"WARNINGS ({len(warnings)})"] + (warnings or ["(none)"])
    log.write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L[5:13]))
    for s in sources:
        print(s[0], s[2:5])
    print("log:", log.resolve())


if __name__ == "__main__":
    main()
