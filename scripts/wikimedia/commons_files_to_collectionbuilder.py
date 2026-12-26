# /// script
# requires-python = ">=3.11"
# ///
"""commons_files_to_collectionbuilder.py - turn a list of Wikimedia Commons image links into CollectionBuilder rows

Reads any text file (a pasted column, a CSV, the JSON of a Google Sheets range) and takes every
Special:FilePath/..., File:... and upload.wikimedia.org link in it, in order, once each. Asks the
Commons API for each file's metadata and page text (50 files per request) and fills title, creator,
date, description, subject, identifier, source, rights, publisher and image links. It understands
the file pages of the Library of Congress, the Metropolitan Museum of Art, Boston Public Library,
the Letterenhuis in Antwerp and the Rijksmuseum; for other files it uses the general fields.

TIFF and PDF files get JPG image links. Image links use only the widths Wikimedia keeps ready
(330, 960, 1280); the full file is used when it is narrower.

Hand-written values go in an extra CSV with a "file" column (the file name) and any of the
CollectionBuilder columns; they replace the looked-up value. Use it for image_alt_text, which the
script leaves empty otherwise.

Writes items.csv and a results-log-*.txt to the current folder. Commons answers are kept in
commons-cache.json, so a second run only asks for what is missing.

Usage:
    uv run scripts/wikimedia/commons_files_to_collectionbuilder.py links.txt --tab my_posters --prefix poster
    uv run scripts/wikimedia/commons_files_to_collectionbuilder.py range.json --subject "Posters by Edward Penfield" --extra extra.csv
    uv run scripts/wikimedia/commons_files_to_collectionbuilder.py links.txt --start 513 --check-images
"""
import argparse, csv, html, json, pathlib, re, time, urllib.parse, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

COLS = ["source_tab", "objectid", "title", "creator", "date", "description", "subject", "identifier",
        "language", "source", "type", "format", "rights", "rightsstatement", "display_template",
        "object_location", "image_small", "image_thumb", "image_alt_text", "genre", "publisher",
        "flickr_photo", "flickr_file"]
API = "https://commons.wikimedia.org/w/api.php"
AGENT = {"User-Agent": "collectionbuilder-rows/1.0"}
LINK = re.compile(r"(?:Special:(?:FilePath|Redirect/file)/|/wiki/File:|upload\.wikimedia\.org/wikipedia/commons/(?:thumb/)?[0-9a-f]/[0-9a-f]{2}/)([^\s\"<>|/?#]+)")
# Categories that describe the museum's collection or the upload, not the picture
NOT_SUBJECTS = re.compile(r"^.$|^\d{4}-\d\d-\d\d$|\(text\)$|^\d{4} in \w+$|^LC TIF|Digitalisate|\bFund\b|\bGift\b|Bequest|Collection$|collection$|restorations|uploaded|redundant|"
                          r"\b(?:in|of) the (?:Metropolitan|Museum|Letterenhuis|Brooklyn|Rijksmuseum|Library)|Metropolitan Museum of Art|"
                          r"in (?:the )?Boston Public Library|IA books|Internet Archive|Media contributed|Federal Collection|Brooklyn Museum", re.I)


def get(url, data=None, tries=6):
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, AGENT), timeout=40) as r:
                return r.read(), r.headers.get_content_type()
        except OSError:
            if n == tries - 1:
                raise
            time.sleep(4 + 3 * n)


def text(value):
    return " ".join(html.unescape(html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).split())


def ask(names, cache):
    """Fill cache[name] with the API's page (imageinfo, categories, wikitext) for every name."""
    missing = [n for n in names if n not in cache]
    for k in range(0, len(missing), 50):
        part = missing[k:k + 50]
        q = dict(action="query", format="json", formatversion=2, redirects=1, titles="|".join("File:" + n for n in part),
                 prop="imageinfo|categories|revisions", iiprop="url|size|mime|extmetadata", iiurlwidth=960,
                 iiextmetadatalanguage="en", clshow="!hidden", cllimit=500, rvprop="content", rvslots="main")
        pages, alias = {}, {}
        while True:
            j = json.loads(get(API, urllib.parse.urlencode(q).encode())[0])
            for a in j["query"].get("normalized", []) + j["query"].get("redirects", []):
                alias[a["from"]] = a["to"]
            for p in j["query"]["pages"]:
                old = pages.setdefault(p["title"], {})
                old.update({key: old.get(key, []) + v if key == "categories" else v for key, v in p.items()})
            if "continue" not in j:
                break
            q.update(j["continue"])
        for n in part:
            t = "File:" + n
            while t in alias:
                t = alias[t]
            if pages.get(t, {}).get("imageinfo"):
                cache[n] = pages[t]
        print(f"{min(k + 50, len(missing))} of {len(missing)} looked up", flush=True)
        time.sleep(1)


def sized(info, width):
    """Link to the picture at one of the ready widths, or the full file when it is narrower."""
    full, thumb = info["url"].split("?")[0], info["thumburl"].split("?")[0]
    web = info["mime"] in ("image/jpeg", "image/png", "image/gif")
    if info["width"] <= width and web:
        return full
    if "/thumb/" in thumb:
        return re.sub(r"/((?:lossy-|lossless-)?(?:page1-)?)\d+px-([^/]*)$",
                      lambda m: f"/{m[1]}{width}px-{m[2]}", thumb.replace("//upload.", "//thumb."))
    return full.replace("//upload.", "//thumb.").replace("/commons/", "/commons/thumb/") + f"/{width}px-" + full.rsplit("/", 1)[1]


def years(value):
    """'1896', '1890-1900' or '' from a Commons date"""
    value = re.split(r"date QS|\(inferred\)", value)[0]
    if m := re.search(r"\b(1[5-9]\d|20\d)0s", value):
        return f"{m[1]}0-{m[1]}9"
    found = list(dict.fromkeys(re.findall(r"\b(1[5-9]\d\d|20\d\d)\b", value)))
    return "-".join(found[:2]) if re.search(r"between|\d\d\d\d ?[-–] ?\d\d\d\d\b", value) else (found or [""])[0]


def last_first(name):
    name = re.sub(r",? ?artist\.?(?=;|$)|\.$", "", name).replace(",,", ",").strip(" ,")
    return name


def describe(page, name):
    """The row's own fields, from the file page."""
    info = page["imageinfo"][0]
    meta = {k: text(str(v.get("value"))) for k, v in info["extmetadata"].items()}
    wiki = page["revisions"][0]["slots"]["main"]["content"]
    note, credit = meta.get("ImageDescription", ""), meta.get("Credit", "")
    raw_credit = str(info["extmetadata"].get("Credit", {}).get("value", ""))

    def field(key):
        m = re.search(rf"\n[ \t]*\|[ \t]*{key}[ \t]*=[ \t]*([^\n]*)", wiki)
        return m[1].strip() if m else ""

    def note_part(key, until):
        m = re.search(rf"(?:^| ){key}: (.*?)(?= (?:{until}):|$)", note)
        return m[1].strip() if m else ""

    row = dict(title="", creator=meta.get("Artist", ""), date=years(meta.get("DateTimeOriginal", "")),
               identifier="", publisher="", flickr_photo="", description="")
    parts = []
    stem = re.sub(r"\.\w{3,4}$", "", name).replace("_", " ")
    if "Local Accession Number" in note:  # Boston Public Library, on Flickr
        labels = ("Local Accession Number|Title|Creator/Contributor|Created/Published|Date issued|Physical description|Summary|Genre|"
                  "Subjects|Notes|Date note|Statement of responsibility|Collection|Location|Rights|Date|Contributor|Edition|Series")
        row["title"] = note_part("Title", labels)
        row["creator"] = note_part("Creator/Contributor", labels)
        row["date"] = years(note_part("Date issued", labels))
        row["identifier"] = note_part("Local Accession Number", labels)
        row["publisher"] = note_part("Created/Published", labels)
        row["extra_subjects"] = [s.strip() for s in note_part("Subjects", labels).split(";")]
        parts = [note_part("Physical description", labels), "Boston Public Library, American Art Posters 1890-1920"]
        if m := re.search(r"flickr\.com/photos/([^/]+/\d+)", raw_credit):
            row["flickr_photo"] = m[1]
    elif "TheMet" in wiki:  # Metropolitan Museum of Art
        row["title"] = field("title")
        row["identifier"] = field("accession number")
        medium = text(re.sub(r"\{\{[Tt]echnique\|([^{}]*)\}\}", lambda m: m[1].replace("|", ", "), field("medium")))
        parts = [medium[:1].upper() + medium[1:], text(field("dimensions")),
                 "Metropolitan Museum of Art", text(field("credit line"))]
        if re.search(r"Creator:Harper", wiki):
            row["publisher"] = "New York : Harper & Brothers"
    elif "Objectnummer: tg:" in note:  # Letterenhuis, Antwerp
        m = re.search(r"Beschrijving (.*?) Gedocumenteerde", note)
        row["title"] = re.sub(r"\s*/\s*", ", ", m[1]) if m else stem.split(", asset ")[0]
        row["creator"] = "; ".join(re.findall(r"ontwerpers: ([A-Z]\w+ [A-Z]\w+)", note.split("Datum")[0]))
        row["identifier"] = re.search(r"Plaatsingsnummer: (\S+)", note + " Plaatsingsnummer: ")[1]
        m = re.search(r"breedte: (\d+) hoogte: (\d+)", note)
        parts = ["Color lithograph" if "leurenlitho" in note else "", f"{int(m[2]) / 10:g} x {int(m[1]) / 10:g} cm" if m else "",
                 "Letterenhuis, Antwerp, poster collection of Museum Vleeshuis"]
    elif "Identificatie Titel" in note:  # Rijksmuseum
        m = re.search(r"Titel\(s\): (.*?) Objecttype", note)
        row["title"] = m[1] if m else stem
        row["identifier"] = re.search(r"Objectnummer: (\S+)", note)[1]
        maker = re.search(r"naar ontwerp van: ([\w ]+?)(?: \(| Datering|,|$)", note)
        row["creator"] = maker[1] if maker else ""
        m = re.search(r"h (\d+) mm × b (\d+) mm", note)
        parts = ["Color lithograph" if "kleurenlithografie" in note else "", f"{int(m[1]) / 10:g} x {int(m[2]) / 10:g} cm" if m else "", "Rijksmuseum, Amsterdam"]
    elif "Creator:Edward Penfield" in wiki and "Brooklyn Museum" in wiki:
        row["title"] = text(re.sub(r"\{\{\w+\|", "", field("[Tt]itle")).replace("''", ""))
        row["identifier"] = (re.search(r"\b(?:\d{4}|\d\d)\.\d+(?:\.\d+)*", field("ID") or field("accession number")) or [""])[0]
        parts = ["Lithograph", "Brooklyn Museum"]
    else:
        m = re.search(r"Title: (.*?)(?= Abstract| Physical description| Notes:|$)", note)
        lccn = re.search(r"LCCN ?(\d+)", name)
        row["title"] = re.sub(r" / .*$", "", m[1]) if m else re.sub(r" ?\(cropped\)| - DPLA - \w+| ?-? ?LCCN ?\d+", "", stem)
        body = note[m.end():] if m else ("" if note == row["title"] else note)
        body = re.sub(r"Abstract/medium:|Abstract:|Physical description:|Notes:", "", body)
        parts = [re.sub(r"\b(Title|Date) from item\.;? ?|This date is inferred\.;? ?|\[device\];? ?", "", body).strip(" .;")]
        if lccn:
            row["identifier"] = "LCCN " + lccn[1]
            parts.append("Library of Congress")
        elif m := re.search(r"NARA - (\d+)", name):
            row["identifier"] = "NARA " + m[1]
            parts.append("U.S. National Archives")
        elif m := re.search(r"Local accession: (\S+?);", wiki):
            row["identifier"] = m[1]
            parts.append("Boston Public Library")
        elif "museu-nacional-dart-de-catalunya" in wiki:
            parts.append("Museu Nacional d'Art de Catalunya, Barcelona")
        elif "LOC-image" in wiki:
            parts.append("Library of Congress")
    row["title"] = re.sub(r"\s+", " ", re.sub(r"[\[\]]", "", text(row["title"]))).strip(" .-") or stem
    row["creator"] = last_first(row["creator"].replace(" (artist)", ""))
    row["description"] = ". ".join(p.strip(" .") for p in parts if p.strip(" .")) + "." if any(parts) else ""
    row["description"] = re.sub(r"\s+", " ", row["description"].replace('""', '"').replace('".".', '".').replace('.".', '."').replace(" ,", ","))
    if "(cropped)" in name or "Extracted from" in wiki:
        row["description"] = (row["description"] + " Detail cut from a larger picture.").strip()
    row["license"] = meta.get("LicenseShortName", "")
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--tab", default="commons_files", help="value for source_tab")
    ap.add_argument("--prefix", default="commons", help="objectid prefix")
    ap.add_argument("--start", type=int, default=1, help="first objectid number")
    ap.add_argument("--subject", action="append", default=[], help="subject to put first on every row")
    ap.add_argument("--creator", action="append", default=[], metavar="'Name=Last, First, dates'", help="write a creator containing Name this way")
    ap.add_argument("--extra", help="CSV with a file column and hand-written values")
    ap.add_argument("--check-images", action="store_true", help="also open every rendered image link")
    args = ap.parse_args()
    start = datetime.now()
    raw = pathlib.Path(args.input).read_text(encoding="utf-8-sig")
    links = [urllib.parse.unquote(html.unescape(m)).replace("_", " ") for m in LINK.findall(raw)]
    names = list(dict.fromkeys(links))
    skipped = [(n, "repeated link") for n, c in Counter(links).items() if c > 1]
    errors, warnings, done = [], [], []
    extra = {}
    if args.extra:
        with open(args.extra, encoding="utf-8-sig", newline="") as f:
            extra = {r.pop("file").replace("_", " "): r for r in csv.DictReader(f)}
        warnings += [(n, "in the extra file but not in the links") for n in extra if n not in names]
    store = pathlib.Path("commons-cache.json")
    cache = json.loads(store.read_text()) if store.exists() else {}
    known = sum(n in cache for n in names)
    try:
        ask(names, cache)
    except Exception as e:
        errors.append(("Commons API", f"stopped early: {e}"))
    store.write_text(json.dumps(cache))
    people = dict(c.split("=", 1) for c in args.creator)
    for n, name in enumerate(names, args.start):
        try:
            page = cache.get(name)
            if not page:
                errors.append((name, "not found on Commons"))
                continue
            info, own = page["imageinfo"][0], describe(page, name)
            for key, full in people.items():
                if key.split()[-1] in own["creator"]:
                    others = [p.strip() for p in own["creator"].split(";") if key.split()[-1] not in p]
                    own["creator"] = "; ".join([full] + (others if re.search(r"\d{4}", own["creator"]) else []))
            cats = [c["title"].split(":", 1)[1] for c in page.get("categories", [])]
            subjects = args.subject + [s for s in own.pop("extra_subjects", []) if s] + [c for c in cats if not NOT_SUBJECTS.search(c)]
            hand = {k: v for k, v in extra.get(name, {}).items() if v}
            own.update({k: v for k, v in hand.items() if k in COLS})
            last = re.findall(r"\d{4}", str(own["date"]))
            old = bool(last) and int(last[-1]) <= 1930
            lic = own.pop("license")
            rights = "Public domain in the United States (published before 1931)" if old else \
                     "Public domain (according to Wikimedia Commons)" if lic in ("Public domain", "CC0") else "Copyright not evaluated"
            if lic.startswith("CC BY"):
                rights += f"; scan by Boston Public Library, {lic}" if "Boston Public Library" in own["description"] else f"; {lic}"
            web = info["mime"] in ("image/jpeg", "image/png", "image/gif")
            row = dict.fromkeys(COLS, "")
            row.update(source_tab=args.tab, objectid=f"{args.prefix}_{n:03}", subject="; ".join(dict.fromkeys(subjects)), language="eng",
                       source=info["descriptionurl"], type="Image;StillImage", format=info["mime"] if web else "image/jpeg", rights=rights,
                       rightsstatement="http://rightsstatements.org/vocab/" + ("CNE" if "not evaluated" in rights else "NoC-US") + "/1.0/",
                       display_template="image", object_location=sized(info, 1280), image_small=sized(info, 960), image_thumb=sized(info, 330))
            row.update({k: v for k, v in own.items() if k in COLS})
            row.update({k: "" if v == "-" else v for k, v in hand.items() if k in COLS})
            blank = [c for c in ("title", "creator", "date", "description", "image_alt_text") if not row[c]]
            if blank:
                warnings.append((name, "empty: " + ", ".join(blank)))
            done.append(row)
        except Exception as e:
            errors.append((name, f"{type(e).__name__}: {e}"))
    if args.check_images:
        def check(job):
            try:
                kind = get(job[1])[1]
                return None if kind.startswith("image/") else (*job, kind)
            except OSError as e:
                return (*job, str(e))
        jobs = [(r["objectid"], r[c]) for r in done for c in ("object_location", "image_small", "image_thumb") if "//thumb." in r[c]]
        with ThreadPoolExecutor(8) as pool:
            errors += [(b[1], f"{b[0]}: image did not load: {b[2]}") for b in pool.map(check, jobs) if b]
    with open("items.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        w.writerows(done)
    end = datetime.now()
    log = f"results-log-{start:%Y-%m-%d_%H%M%S}.txt"

    def section(head, items):
        return [f"{head} ({len(items)})"] + ([f"{a}\n    {b}" for a, b in items] or ["(none)"]) + [""]

    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).seconds}s)",
             f"Input : {args.input}", "Output: items.csv, commons-cache.json", "",
             "SUMMARY", f"total: {len(names)}", f"done this run: {len(done)}", f"already looked up in an earlier run: {known}",
             f"skipped on purpose: {len(skipped)}", f"errors: {len(errors)}", f"warnings: {len(warnings)}", ""]
    lines += section("SUCCESSFUL: WRITTEN", [(d["source"], f"{d['objectid']} {d['title']}") for d in done])
    lines += section("SKIPPED ON PURPOSE: repeated link", skipped) + section("ERRORS", errors) + section("WARNINGS", warnings)
    with open(log, "x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"{len(done)} written, {len(skipped)} left out, {len(errors)} errors, {len(warnings)} warnings\nLog: {log}")


if __name__ == "__main__":
    main()
