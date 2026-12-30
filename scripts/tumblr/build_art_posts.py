#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
build_art_posts.py - Saved art clippings (.md) -> Tumblr-ready markdown posts in one zip.

What it does:
- Reads a folder of saved web clippings (Creazilla, V&A, Design Reviewed, Public
  Domain Review, Art UK, Commons, posterarc, and so on) and pairs every image URL
  with its title and text. One parser per source, listed in SOURCES.
- Writes one post per artwork or theme, never more than 30 images each (Tumblr's
  limit per post on the web). Each post is: H1 title, image blocks (URL, line
  break, text), source credit, then tags in two
  tiers: Close Matches (3-8) and Related Sphere (25-50), most relevant first.
- Uses art_posts_data.json for captions read by eye from posters and covers that
  had no text, and for the tag sets.
- Writes omitted.md next to the zip, listing every source image left out and why.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/tumblr/build_art_posts.py --input clippings/ --output out/
    uv run scripts/tumblr/build_art_posts.py --input clippings/ --output out/ --vam vam/          # V&A API records, one O123.json each
    uv run scripts/tumblr/build_art_posts.py --input clippings/ --output out/ --larger larger.tsv  # url <TAB> larger url
"""

import argparse
import fnmatch
import json
import re
import sys
import unicodedata
import urllib.parse as up
import zipfile
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path

MAX_IMAGES = 30
DR = "https://designreviewed.com"
IMG = re.compile(r"!\[((?:[^\]\\]|\\.|\[[^\]]*\])*)\]\((\S+?)(?:\s+\"[^\"]*\")?\)")
DATA = json.loads((Path(__file__).parent / "art_posts_data.json").read_text(encoding="utf-8"))

POSTS, OMITTED, WARNINGS, DROPPED = [], [], [], []
VAM, LARGER, USED = {}, {}, set()


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------

def slug(s):
    s = re.sub(r"[’'‘`]", "", s).replace("&", " and ").replace("ß", "ss").replace("ø", "o").replace("Ø", "O")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def clean(s):
    """Drop anchors, footnote links and stray images; keep real links and emphasis."""
    s = IMG.sub("", s)
    s = re.sub(r"\[\]\([^)]*\)", "", s)
    s = re.sub(r"\[\^?\d+\]\([^)]*#fn[^)]*\)", "", s)
    return re.sub(r"[ \t]+", " ", s).strip()


def lines(t):
    return [x.strip() for x in t.split("\n") if x.strip()]


def link(name, url):
    return f"[{name}]({url})"


def block(url, *text):
    """One image and its paired text. Records the source URL as used."""
    USED.add(url)
    text = [x for x in text if x]
    long = sum(map(len, text)) > 900 or any("\n" in x for x in text)
    return (LARGER.get(url, url), ("\n\n" if long else "  \n").join(text))


def body(t):
    return re.sub(r"\A---\n.*?\n---\n", "", t, count=1, flags=re.S)


def tag_set(title):
    """The written tag set for a post, matched on its file name: (close, related) or None."""
    for pattern, close, related in DATA["tags"]:
        if fnmatch.fnmatch(slug(title), pattern):
            return close.split(", "), related.split(", ")
    return None


def post(title, blocks, credit, close, rel, extra=(), intro=""):
    """Queue a post. close/rel/extra build fallback tags for a post with no written tag set."""
    seen, uniq = set(), []
    for b in blocks:
        if b[0] not in seen:
            seen.add(b[0])
            uniq.append(b)
    written = tag_set(title)
    if written:
        ctags, rtags = written
    else:
        WARNINGS.append((title, "no tag set in art_posts_data.json; fallback tags used"))
        hay = (title + " " + intro + " " + credit + " " + " ".join(re.sub(r"\]\([^)]*\)", "]", b[1]) for b in uniq))
        hay = f"-{slug(hay)}-{slug(re.sub(r'[’\']s?', ' ', hay))}-"
        ctags = [x for x in OrderedDict.fromkeys(filter(None, map(slug, close)))]
        DROPPED.extend((x, title) for x in ctags if f"-{x}-" not in hay)
        ctags = [x for x in ctags if f"-{x}-" in hay][:7]
        for b in uniq:  # short of names: use item titles
            x = slug((re.findall(r"^\*\*(.+?)\*\*", b[1]) or [""])[0].split(",")[0])
            if len(ctags) < 6 and 2 <= x.count("-") + 1 <= 5 and not re.search(r"\d|^png|print$|design|illustration|untitled|worlds-classics", x) and x not in ctags:
                ctags.append(x)
        pool = list(map(slug, extra)) + DATA["related"][rel]
        rtags = [x for x in OrderedDict.fromkeys(pool) if x and x not in ctags][:23]
    POSTS.append(dict(title=title, blocks=uniq, credit=credit, close=ctags, rel=rtags, intro=intro))


def parts(items, n=MAX_IMAGES):
    """Split into the fewest even parts of at most n."""
    k = max(1, -(-len(items) // n))
    q, r = divmod(len(items), k)
    out, i = [], 0
    for j in range(k):
        m = q + (j < r)
        out.append(items[i:i + m])
        i += m
    return out


def render(p):
    out = [f"# {p['title']}", ""]
    if p["intro"]:
        out += [p["intro"], ""]
    for url, text in p["blocks"]:
        out += [f"{url}  ", text, ""]
    out += [f"Source: {p['credit']}", "", "**Close Matches**  ", ", ".join(p["close"]), "",
            "**Related Sphere**  ", ", ".join(p["rel"]), ""]
    text = "\n".join(out)
    for u in DATA["dead_links"]:  # keep the words, drop links that return 404
        text = re.sub(r"\[((?:[^\[\]]|\\.)*)\]\(" + re.escape(u) + r"\)", r"\1", text)
    return text


# --------------------------------------------------------------------------
# Creazilla
# --------------------------------------------------------------------------

CZ = re.compile(r"\[!\[(.*?)\]\((https://cdn\.creazilla\.com/[^)\s]+)\)\]\((https://creazilla\.com/media/[^)\s]+)\)"
                r"\s*\n\s*((?:\[[^\]]*\]\(https://creazilla\.com/search/[^)]*\))*)")


def creazilla(t):
    d = OrderedDict()
    for title, img, page, tags in CZ.findall(t):
        key = page.split("/")[5]
        USED.add(img)
        d.setdefault(key, dict(title=title.strip(), img=img, page=page,
                               tags=" ".join(re.findall(r"\[([^\]]*)\]", tags)).lower()))
    return list(d.values())


def cz_block(x):
    return block(x["img"], f"**{x['title']}**", link("Creazilla", x["page"]))


def cz_artists(items):
    out = []
    for x in items:
        p = [y.strip() for y in x["title"].split(",")]
        for y in p[1:]:
            if re.fullmatch(r"[A-ZÉ][\w\-'.é]+(?: [\w\-'.éü]+){1,3}", y) and not re.search(r"\d|circa|between|before|Duke|Queen|Earl|Book|Lady|Princess", y):
                out.append(y)
                break
    return [a for a, _ in Counter(out).most_common(7)]


CZ_CREDIT = "[Creazilla]({}). Public domain."


def src_books(t):
    items = creazilla(t)
    conf = [x for x in items if "LifeAndWorks" in x["title"]]
    for x in conf:
        OMITTED.append((x["img"], "duplicate of the image in the Confucius post"))
    items = [x for x in items if x not in conf]
    g = OrderedDict((k, []) for k in ("made", "sacred", "scenes", "early", "late"))
    made = (r"book cover|book -|prayer ?book|book of|gazette|bitte bitte|wunderhaus|küchenmeister|graduale|zangezi|urizen|"
            r"essence of painting|caldecott|su song|berberis|gyldendal|ottheinrich|wood00|palais de la cite|suprematism|thel ")
    sacred = (r"saint|\bst\.|christ(?!ian)|jeremiah|daniel's|ezekiel|joshua|red sea|judith|tobi(?:t|as)|virgin|aeneas|saraswathi|"
              r"\bclio\b|prospero|vision of|magdalena|allegory of|minerva")
    scenes = (r"reading|lecture|story book|chess|moulin|viola|literary gathering|lollards|progress|squadron|css|sanfrancisco|"
              r"yalta|domestic hours|dixon|ambassadors|missal|inupiat|syndics|musa")
    for x in items:
        s = x["title"].lower()
        if "portrait of dante" not in s and re.search(made, s) and "strang" not in s:
            g["made"].append(x)
        elif re.search(sacred, s) and "swedenborg" not in s:
            g["sacred"].append(x)
        elif re.search(scenes, s):
            g["scenes"].append(x)
        else:
            y = re.findall(r"\b(1[3-9]\d\d)\b", re.sub(r"\([^)]*\)", "", x["title"])) or re.findall(r"1[3-9]\d\d", s)
            g["early" if y and int(y[0]) < 1760 else "late"].append(x)
    names = dict(made=("Book Covers, Manuscripts and Illustrated Pages", "books", ["book-covers", "manuscript-pages"]),
                 sacred=("Books in Sacred, Mythological and Literary Art", "books", ["religious-art", "mythology"]),
                 scenes=("Readers, Scenes and History with Books", "books", ["genre-painting", "readers-in-art"]),
                 early=("Portraits with Books: 16th to Mid-18th Century", "portrait", ["17th-century-art", "renaissance-portraits"]),
                 late=("Portraits with Books: Late 18th Century Onward", "portrait", ["18th-century-art", "19th-century-art"]))
    for k, xs in g.items():
        title, rel, extra = names[k]
        ps = parts(xs)
        for i, p in enumerate(ps, 1):
            post(title + (f", Part {i}" if len(ps) > 1 else ""), [cz_block(x) for x in p],
                 CZ_CREDIT.format("https://creazilla.com/"),
                 cz_artists(p) or [x["title"] for x in p], rel, extra)


def src_hypnerotomachia(t):
    items = creazilla(t)
    hough = [x for x in items if "Houghton" in x["title"]]
    a336 = sorted((x for x in items if x["title"].startswith("A336080")), key=lambda x: x["title"])
    rest = [x for x in items if x not in hough and x not in a336]
    base = ["hypnerotomachia-poliphili", "poliphili", "poliphilo"]
    cred = CZ_CREDIT.format("https://creazilla.com/")

    def sig(x):
        m = re.search(r"([a-zA-Z])(\d+)\W*$", x["title"])
        return (m.group(1).lower(), int(m.group(2))) if m else ("~", 0)
    ps = parts(sorted(hough, key=sig))
    for i, p in enumerate(ps, 1):
        post("Hypnerotomachia Poliphili: Houghton Library Copy" + (f", Part {i}" if len(ps) > 1 else ""),
             [cz_block(x) for x in p], "Houghton Library, Harvard University, WKR 3.5.4, via " + cred,
             base + ["houghton-library", "wkr-3-5-4", "harvard-university"], "hyp")
    ps = parts(a336)
    for i, p in enumerate(ps, 1):
        post(f"Hypnerotomachia Poliphili: Scans A336080, Part {i}", [cz_block(x) for x in p], cred,
             base + ["a336080"], "hyp", ["xylography"])
    post("Hypnerotomachia Poliphili: The Met Copy and Related Works", [cz_block(x) for x in rest], cred,
         base + ["metropolitan-museum-of-art", "le-songe-de-poliphile", "eustache-le-sueur", "leon-battista-alberti"], "hyp")


def src_confucius(t):
    m = re.search(r"!\[(LifeAnd[^\]]*)\]\((\S+?)\)\s*\n+# .*?\n+(.*?)\n+Download", t, re.S)
    post("Life and Works of Confucius (1687)",
         [block(m.group(2), f"**{m.group(1)}**", clean(m.group(3)), "Prospero Intorcetta, Philippe Couplet, et al.")],
         "[Wikimedia Commons](https://commons.wikimedia.org/wiki/File:LifeAndWorksOfConfucius1687.jpg) via "
         "[Creazilla](https://creazilla.com/). Public Domain (CC0).",
         ["confucius", "confucius-sinarum-philosophus", "prospero-intorcetta", "philippe-couplet", "life-and-works-of-confucius",
          "four-books", "confucian-temple"], "chin", ["1687"])
    items = creazilla(t)
    key = r"confuc|chin(?:a|ese|ois)|sinens|sinic|shen f|jesuit|kircher|peking|beijing|tartar|qing|kangxi|ricci|schall|verbiest|couplet|macao|canton"
    a = [x for x in items if re.search(key, (x["title"] + " " + x["tags"]).lower())]
    b = [x for x in items if x not in a]
    for xs, title, rel, close in ((a, "Confucius and China in Prints and Paintings", "chin", ["confucius", "confucius-sinarum-philosophus"]),
                                  (b, "Chinese Paintings, Calligraphy and Scenes", "chin", [])):
        ps = parts(xs) if xs else []
        for i, p in enumerate(ps, 1):
            post(title + (f", Part {i}" if len(ps) > 1 else ""), [cz_block(x) for x in p],
                 CZ_CREDIT.format("https://creazilla.com/"), close + cz_artists(p), rel, ["chinese-painting", "calligraphy"] if xs is b else ["17th-century-art"])


# --------------------------------------------------------------------------
# V&A
# --------------------------------------------------------------------------

def vam_block(url, page, title="", artist="", date="", venue=""):
    oid = re.search(r"/(O\d+)", page).group(1)
    r = VAM.get(oid, {})
    who = "; ".join(OrderedDict.fromkeys(a["name"]["text"] for a in r.get("artistMakerPerson", []))) or artist
    when = "; ".join(OrderedDict.fromkeys(d["date"]["text"] for d in r.get("productionDates", []))) or date
    desc = re.sub(r"</?\w+>", "", r.get("briefDescription", "")).strip()
    facts = ", ".join(x for x in (who, when) if x)
    acc = f"Accession no. {r['accessionNumber']}." if r.get("accessionNumber") else ""
    given = r.get("creditLine", "").strip()
    big = re.sub(r"/full/\d+,/", "/full/2200,/", url)
    USED.add(url)
    if not r:
        WARNINGS.append((page, "no V&A API record; used the clipping's text only"))
    return block(big, f"**{title}**", facts, desc if desc and desc != title else "", " ".join(x for x in (acc, given) if x),
                 link("V&A" + (f", {venue}" if venue else ""), page)), r


VAM_CREDIT = "Victoria and Albert Museum, London. [V&A Explore the Collections]({}). Artwork public domain; photographs © Victoria and Albert Museum, London."

DEBRY = [
    ("Theodor de Bry: Emblemata Nobilitati", r"Emblemata Nobilitati", ["emblemata-nobilitati", "cartouches"], ["emblems", "emblem-books", "coats-of-arms"]),
    ("Theodor de Bry: Knives, Sheaths, Sword Hilts and Weapons", r"kni[fv]e|dagger|weapon|scissor|sheath|fork|sword", ["knife-handles", "dagger-sheaths"], ["cutlery", "arms-and-armour"]),
    ("De Bry Pendants, Jewellery and Goldsmiths' Designs", r"pendant|goldsmith|brooch|girdle|chatelaine|thimble", ["daniel-mignot", "pendants", "henri-le-roy"], ["jewellery-design", "renaissance-jewellery"]),
    ("De Bry Flowers in Ornamental Vases and Ornamented Dishes", r"flowers|dish|bowl|metalwork|Golden Age|Epigramme|Sardanapal", ["jacob-kempener", "ornamented-dishes"], ["flowers", "vases", "roman-emperors"]),
    ("De Bry Grotesque Ornament, Alphabet and Portrait Roundels", r"grotesque|Alphati|roundel|arabesque|fountains|ornament|theme of death|vanitas", ["nova-alphati", "grotisch"], ["alphabets", "vanitas"]),
    ("De Bry: Sir Philip Sidney's Funeral and the Lives of the Sultans", r"Sidney|Sultanorum", ["philip-sidney", "thomas-lant", "vitae-et-icones-sultanorum-turcicorum", "jean-jacques-boissard"], ["funeral-procession", "ottoman-sultans", "elizabethan-england"]),
    ("Les Danseuses de l'Opéra: Lithographs by Alophe", r"Danseuses|Bal de l'Op", ["les-danseuses-de-lopera", "alophe", "marie-taglioni", "emma-livry", "carolina-rosati"], ["ballet", "ballerinas", "paris-opera", "lithography", "19th-century-ballet", "dance-history", "costume"]),
    ("From the V&A De Bry Search: Voyages, Objects and Paintings", r"", ["james-ward", "abraham-cooper", "raffet", "congo", "leslie-hurry"], ["oil-painting", "animals-in-art", "stoneware", "furniture"]),
]


def src_debry(t):
    pat = re.compile(r"- \[\s*\n\s*!\[(.*?)\]\((https://framemark[^)]+)\)\s*\n(.*?)\n\s*\]\((https://collections\.vam[^)]+)\)", re.S)
    g = OrderedDict((d[0], []) for d in DEBRY)
    for alt, img, txt, page in pat.findall(t):
        p = lines(txt)
        if len(p) == 3:
            p.insert(1, "")
        b, r = vam_block(img, page, p[0], p[1], p[2], p[3])
        hay = r.get("briefDescription", "") + " " + p[0]
        g[next(d[0] for d in DEBRY if re.search(d[1], hay))].append(b)
    for title, _, close, extra in DEBRY:
        ps = parts(g[title])
        base = [] if "Danseuses" in title else ["theodor-de-bry"]
        if "De Bry" in title and "Theodor" not in title:
            base.append("johann-theodor-de-bry")
        for i, p in enumerate(ps, 1):
            if p:
                post(title + (f", Part {i}" if len(ps) > 1 else ""), p,
                     VAM_CREDIT.format("https://collections.vam.ac.uk/search/?q=de%20bry"), base + close, "orn", extra)


def src_newart(t):
    pat = re.compile(r"\[!\[([^\]]*)\]\((https://framemark[^)\s]+)\)\]\((https://collections\.vam\.ac\.uk/item/(O\d+)[^\s)]*)")
    seen, brad, rest, craft = set(), [], [], []
    for alt, img, page, oid in pat.findall(t):
        USED.add(img)
        if img in seen:
            continue
        seen.add(img)
        title = re.sub(r"^untitled ", "", alt) or VAM.get(oid, {}).get("objectType", "")
        page = f"https://collections.vam.ac.uk/item/{oid}/"
        b, r = vam_block(img, page, title)
        hay = r.get("briefDescription", "") + json.dumps(r.get("artistMakerPerson", []))
        kind = r.get("objectType", "").lower()
        if re.search(r"Will(?: H\.)? Bradley|Bradley, Will H|Chap-Book", hay + title):
            brad.append(b)
        else:
            (rest if re.search(r"photo|print|drawing|music|carte|sketch|cartoon|caric", kind) else craft).append(b)
    cred = VAM_CREDIT.format("https://collections.vam.ac.uk/").replace("Artwork public domain; p", "P")
    post("Will H. Bradley Posters and The Chap-Book", brad, VAM_CREDIT.format("https://collections.vam.ac.uk/"),
         ["will-h-bradley", "the-chap-book", "the-inland-printer", "victor-bicycles", "stone-and-kimball", "frank-hazenplug", "pegasi"], "poster")
    post("Bradley and Thanksgiving at the V&A: Prints, Drawings and Photographs", rest, cred,
         ["horace-walter-nicholls", "h-w-nicholls", "james-gillray", "gillray", "basil-bradley", "isaac-bradley", "freddie-reed", "christopher-robin"], "vict")
    post("Bradley at the V&A: Textiles, Dress, Ceramics and Design", craft, cred,
         ["whirlpools", "tampico", "martin-bradley", "t-bradley", "bradleys", "liberty", "samuel-bradley", "nora-bradley", "h-and-r-daniel"], "vict")
    m = re.findall(r"\[!\[([^\]]*)\]\((https://sevenroads\S+?)\)\]\((https://sevenroads\S+?)\)", t)
    size = ["45mm x 54mm, ca. 1920s. Courtesy of Michael Kunze.", "38mm x 43mm, ca. 1920s. Courtesy of Michael Kunze.", "37mm x 7mm, ca. 1955."]
    bl = []
    for (alt, small, big), s in zip(m, size):
        USED.add(small)
        bl.append(block(big, "**Bowes & Bowes, New & Second-hand Booksellers, Cambridge, England**", s))
    post("Bowes & Bowes Booksellers' Labels", bl, "[Seven Roads Gallery of Book Trade Labels](https://sevenroads.org/Bookish.html)",
         ["bowes-and-bowes", "bowes-and-bowes-cambridge", "michael-kunze"], "label")


# --------------------------------------------------------------------------
# Design Reviewed
# --------------------------------------------------------------------------

DR_CREDIT = "[Design Reviewed]({}). Rights remain with the original designers and publishers."


def cards(t):
    """[ image / text... ](url) cards -> (alt, img, [text lines], url)."""
    pat = re.compile(r"\[\s*!\[([^\]]*)\]\((\S+?)(?:\s+\"[^\"]*\")?\)\s*\n(.*?)\n?\s*\]\((https://designreviewed[^)\s]+)\)", re.S)
    return [(a, i, lines(x), u) for a, i, x, u in pat.findall(t) if ".svg" not in i]


def src_magazines(t):
    items = []
    for alt, img, txt, url in cards(t[t.index("titles in the archive"):]):
        if "/series/" not in url:
            continue
        head = next((x[4:] for x in txt if x.startswith("### ")), alt)
        meta = next((x for x in txt if re.search(r"\d+ issues?$", x)), "")
        desc = " ".join(x for x in txt if x != meta and not x.startswith("### "))
        cap = "" if re.match(r"(?i)scan[- ]?\d|img|dsc", alt) else re.sub(r"( copy| scaled| Full)*( e\d{9,})?$", "", alt)
        items.append((head, block(img, f"**{head}**", meta, desc, f"Shown: {cap}" if cap else "", link("Design Reviewed", url))))
    intro = "Periodicals are one of the largest parts of the archive. Some titles are single issues, others substantial or near complete runs, each with its own page, issue list and cover designers."
    for i, p in enumerate(parts(items), 1):
        post(f"Magazines and Publications, Part {i}: {p[0][0]} to {p[-1][0]}", [b for _, b in p],
             DR_CREDIT.format(DR + "/magazines-and-publications/"), [h for h, _ in p[::max(1, len(p) // 7)]], "mag", intro=intro if i == 1 else "")


def src_1960s(t):
    intro = "\n\n".join(clean(x) for x in lines(t[t.index("# 1960s Graphic Design") + 22:t.index("[Browse the artefacts]")]))
    about = "\n\n".join(clean(x) for x in lines(t[t.index("## About 1960s") + 14:t.index("## Graphic design from the 1960s")]))
    f1 = re.search(r"!\[Graphic design from the 1960s\]\((\S+?)\)", t).group(1)
    f2 = re.search(r"!\[(Forum[^\]]*)\]\((\S+?)\)", t)
    bl = [block(f1, "**World Design Conference**", "Art director Ryuichi Yamashiro. Artist Kazumasa Nagai. Scanned from 1960 Annual of Advertising Art in Japan."),
          block(f2.group(2), f"**{f2.group(1)}**", about)]
    art = []
    for alt, img, txt, url in cards(t):
        head = next((x[3:] for x in txt if x.startswith("## ")), alt)
        rest = [x for x in txt if not x.startswith("## ")]
        if "/artefacts/" in url:
            bl.append(block(img, f"**{head}**", "Crate label, America, c. 1960s.", link("Design Reviewed", url)))
        elif "/designer/" in url or "/studio" in url:
            bl.append(block(img, f"**{head}**", "Key designer of the 1960s.", link("Design Reviewed", url)))
        elif "/articles/" in url or "/designer-friday/" in url or rest:
            art.append(block(img, f"**{head}**", *[clean(x) for x in rest], link("Read the article", url)))
    ex = [block(i, f"**{n}**", link("Design Reviewed", u)) for n, i, u in
          re.findall(r"^- \[([^\]!]+)!\[\]\((\S+?)\)\]\((\S+?)\)", t[t.index("## Explore further"):], re.M)]
    cred = DR_CREDIT.format(DR + "/decade/1960s/")
    post("1960s Graphic Design", bl, cred, ["ryuichi-yamashiro", "kazumasa-nagai", "kees-nieuwenhuijzen", "wim-crouwel", "herb-lubalin", "willem-sandberg", "ken-garland"],
         "gd", ["1960s-design", "crate-labels", "california-fruit-labels"], intro)
    post("1960s Graphic Design: Articles and Further Reading", art + ex, cred,
         ["hans-hillmann", "saul-bass", "savo", "idea-magazine", "henrion-design-associates", "bob-salpeter", "die-kleine-filmkunstreihe"],
         "gd", ["1960s-design", "matchbox-labels", "lottery-tickets", "film-titles"])


def src_themes(t):
    sec = t[t.index("## All themes"):]
    bl = []
    for alt, img, txt, url in cards(sec):
        desc = [clean(x) for x in txt if not x.startswith("## ") and x not in ("Members Only Content", "Illustration")]
        bl.append(block(img, f"**{alt}**", *desc, link("Design Reviewed", url)))
    bl = list(OrderedDict((b[1].split("  \n")[0], b) for b in reversed(bl)).values())[::-1]
    names = [re.match(r"\*\*(.*?)\*\*", b[1]).group(1) for b in bl]
    post("Design Themes", bl, DR_CREDIT.format(DR + "/design-themes/"), names, "gd", names,
         "Artefacts from the archive brought together by subject, from birds and travel to Christmas and the Olympics.")


def src_drcollection(t):
    bl = []
    for alt, img, txt, url in cards(t[t.index("## What the collection contains"):]):
        if txt and "/artefacts/" not in url and "workshops" not in url:
            bl.append(block(img, f"**{alt}**", *[clean(x) for x in txt], link("Design Reviewed", url)))
    m = re.search(r"# The Design Reviewed collection\s*\n+(.*?)\n", t)
    post("The Design Reviewed Collection", bl, DR_CREDIT.format(DR + "/about/the-design-reviewed-collection/"),
         ["design-reviewed", "idea-323", "exempla-graphica", "stedelijk-museum", "willem-sandberg", "wim-crouwel", "alain-cornic"], "gd",
         ["bradford", "exhibition-catalogues", "cartoguide"], clean(m.group(1)))


# --------------------------------------------------------------------------
# Essays and illustrated articles: text runs on from each image
# --------------------------------------------------------------------------

def article(t, caption=True):
    """-> (intro paragraphs, blocks). Each image takes the text up to the next image."""
    intro, bl, cur = [], [], None
    for ln in lines(t):
        ln = re.sub(r"^\[!(.*?)\]\((?!.*!\[)[^)]*\)$", r"!\1", ln) if ln.startswith("[![") else ln
        m = IMG.match(ln)
        if m:
            cur = [m.group(2), [m.group(1)], []]
            bl.append(cur)
            continue
        c = clean(ln)
        if not c or c == "---":
            continue
        (cur[2] if cur else intro).append(c)
    return intro, bl


def src_magic(t):
    t = t[t.index("What allowed occultism"):t.index("NotesShow Notes")].replace("Published\n", "")
    t = re.sub(r"\n(?:Published\s*\n+)?April 22, 2026", "", t)
    intro, bl = article(t)
    post("Magic by Return of Post: How Mail Order Delivered the Occult",
         [block(u, *(["**" + p[0] + "**"] + p[1:] if p else [a[0]])) for u, a, p in bl],
         "Essay by [Allan Johnson](https://publicdomainreview.org/contributors/#allan-johnson), "
         "[The Public Domain Review](https://publicdomainreview.org/essay/magic-by-return-of-post/), April 22, 2026. Image sources are linked in each caption; those marked IAPSOP are CC BY-NC.",
         ["mail-order-magic", "sydney-flower", "de-laurence", "harvey-spencer-lewis", "amorc", "paul-foster-case", "mystic-brotherhood-university"],
         "occ", ["tarot", "personal-magnetism"], "\n\n".join(intro))


def src_sexmagician(t):
    t = t[t.index("Erotic magic, Black emancipation"):t.index("NotesShow Notes")]
    t = re.sub(r"\nPublished\s*\n+February 8, 2023", "", t)
    t = re.sub(r"\n※Indexed under….*?(?=\n!\[)", "\n", t, flags=re.S)
    intro, bl = article(t)
    post("The Emancipatory Visions of a Sex Magician: Paschal Beverly Randolph’s Occult Politics",
         [block(u, *(["**" + p[0] + "**"] + p[1:] if p else [a[0]])) for u, a, p in bl],
         "Essay by [Lara Langer Cohen](https://publicdomainreview.org/contributors/#lara-langer-cohen), "
         "[The Public Domain Review](https://publicdomainreview.org/essay/the-emancipatory-visions-of-a-sex-magician/), February 8, 2023. Image sources are linked in each caption.",
         ["paschal-beverly-randolph", "eulis", "after-death", "magia-sexualis", "rosicrucia", "thomas-nast", "john-martin"],
         "occ", ["black-history", "emancipation", "reconstruction-era", "juneteenth", "watch-night"], "\n\n".join(intro))


def src_middleages(t):
    t = t[t.index("## The Middle Ages (500 - 1500)") + 31:t.index("### Do you Wish to own")]
    t = re.sub(r"\n_Your support means a lot.*?\n", "\n", t)
    t = re.sub(r"\n+\*\*Patterns:\*\*.*", "", t, flags=re.S)
    intro, bl = article(t)
    post("The Middle Ages (500 - 1500)", [block(u, *(["**" + p[0] + "**"] + p[1:] if p else [a[0]])) for u, a, p in bl],
         "[Epochs of Fashion](https://www.epochs-of-fashion.com/the-epochs/middle-ages/). Illustrations marked © Epochs of Fashion are not public domain.",
         ["hennin", "houppelande", "cotehardie", "surcot", "bliaut", "escoffion", "petrus-christus"], "med", (), "\n\n".join(intro))


# --------------------------------------------------------------------------
# Book covers
# --------------------------------------------------------------------------

PARTS = [("cat", "catalog page"), ("djfront", "front of dust jacket"), ("djback", "back of dust jacket"), ("djrevall", "reverse of dust jacket"),
         ("djall", "full dust jacket"), ("3djs", "three dust jackets"), ("bind", "binding"), ("halftit", "half-title page"), ("tit", "title page"),
         ("cr", "copyright page"), ("pr", "printing page"), ("logo", "logo"), ("end", "endpapers")]


def series(t, series_name):
    pend, out, intro, tail = [], [], [], []
    for ln in lines(t):
        imgs = list(IMG.finditer(ln))
        if imgs and "wp-content/uploads" in ln:
            m = re.match(r"\[!\[[^\]]*\]\((\S+?)\)\]\((\S+?)\)", ln)
            small, big = (m.group(1), m.group(2)) if m else (imgs[0].group(2),) * 2
            USED.add(small)
            stem = big.rsplit("/", 1)[1].rsplit(".", 1)[0]
            yr = re.search(r"_(1\d{3})_", stem)
            tail_ = stem.split("_")[-1]
            what = next((v for k, v in PARTS if tail_.startswith(k)), "illustration")
            num = re.search(r"cat(\d+)$", tail_)
            label = f"{series_name}{', ' + yr.group(1) if yr else ''}: {what}{' ' + num.group(1) if num else ''}"
            entry = re.match(r"\*\*#\d+", pend[0]) if pend else None
            out.append((stem, block(big, *([] if entry else [f"**{label}**"]), *pend)))
            pend = []
        elif not imgs:
            c = clean(ln)
            if c and c != "---" and not c.startswith("#") and "Proudly powered" not in c:
                pend.append(c)
    return out, pend


def src_harper(t):
    out, tail = series(t, "Harper Perennial Classics")
    ed = [b for s, b in out if not re.search(r"djfront6\d", s)]
    ja = [b for s, b in out if re.search(r"djfront6\d", s)]
    cred = "[A Series of Series](https://seriesofseries.com/harper-perennial-classic/). Jacket art not public domain; illustrators credited where the source names them."
    close = ["harper-perennial-classics", "harper-and-row", "harper-modern-classics"]
    post("Harper Perennial Classics: The Series, 1965-1968", ed, cred, close + ["bob-pepper"], "cover", ["1960s-design"])
    ps = parts(ja)
    for i, p in enumerate(ps, 1):
        ill = re.findall(r"Jacket illustration:[^A-Z]*([A-Z][\w.]+(?: [A-Z][\w.]+){1,2})", " ".join(b[1] for b in p))
        post("Harper Perennial Classics: Jacket Illustrations" + (f", Part {i}" if len(ps) > 1 else ""), p, cred,
             close[:2] + [x for x, _ in Counter(ill).most_common(5)], "cover", ["1960s-design"])


def src_oxford(t):
    out, tail = series(t, "World’s Classics")
    cut = next(i for i, (s, b) in enumerate(out) if "_1929_" in s and "logo" not in s)
    cred = "[A Series of Series](https://seriesofseries.com/worlds-classics/)."
    for xs, title, c in ((out[:cut], "Oxford World's Classics: Grant Richards and Ruskin House, to 1907", ["grant-richards", "john-ruskin", "henry-frowde", "george-allen"]),
                         (out[cut:], "Oxford World's Classics: Jackets and Bindings, 1929-1965", ["walter-bagehot", "the-english-constitution", "west-african-explorers", "henry-mayhew"])):
        post(title, [b for _, b in xs], cred, ["worlds-classics", "oxford-worlds-classics", "oxford-university-press"] + c, "cover")


def src_gorey(t):
    line = max(t.split("\n"), key=len)
    found = [m.group(2) for m in IMG.finditer(t)]
    caps = re.split(r"!\[[^\]]*\]\([^)]*\)", line)[1:]
    caps = [""] + [c.strip() for c in caps]
    bl = []
    for (u, cap, name) in zip(found, caps, DATA["gorey"]):
        title, who = name.split("|")
        bl.append(block(u, f"**{title}**", who, cap))
    head = bl.pop(0)
    OMITTED.append((found[0], "page header, a crop of the cover of The Wanderer"))
    paras = [clean(x) for x in lines(t) if not x.startswith("![") and not x.startswith("http") and not x.startswith("## ") and "Emily Temple" not in x]
    cred = "[Edward Gorey's Illustrated Covers for Literary Classics](https://lithub.com/edward-goreys-illustrated-covers-for-literary-classics/), Emily Temple, Literary Hub, April 13, 2018. Covers by Edward Gorey; not public domain."
    a, b = bl[:18], bl[18:]
    post("Edward Gorey's Illustrated Covers for Literary Classics, 1953-1957", a, cred,
         ["edward-gorey", "doubleday-anchor", "lafcadios-adventures", "the-wanderer", "the-secret-agent", "amerika", "redburn"], "cover", ["gothic-illustration", "macabre"], "\n\n".join(paras))
    post("Edward Gorey's Illustrated Covers for Literary Classics, 1958-1984", b, cred,
         ["edward-gorey", "doubleday-anchor", "a-hero-of-our-time", "the-war-of-the-worlds", "come-back-dr-caligari", "freaky-friday", "old-possums-book-of-practical-cats"], "cover", ["gothic-illustration", "macabre"])


def src_secondhand(t):
    labels = ("Title", "Author", "Publisher", "Year", "Location", "Designer")
    items = []
    chunks = re.split(r"(?=!\[\]\(https://cdn\.prod\.website-files)", t)[1:]
    for c in chunks:
        u = IMG.match(c).group(2)
        f, key = {}, None
        for x in lines(c)[1:]:
            if x in labels and x not in f and (key is None or key in f or labels.index(x) == labels.index(key) + 1):
                key = x
            elif key and key not in f:
                f[key] = x
        yr = re.search(r"\d{4}", f.get("Year", ""))
        items.append((int(yr.group()) if yr else 9999, f, u))
        if not f.get("Title"):
            WARNINGS.append((u, f"missing Title in {f}"))
    items.sort(key=lambda x: x[0])
    for p in parts(items, 28):
        ys = [y for y, _, _ in p if y < 9999]
        bl = [block(u, f"**{f.get('Title', '')}**", f.get("Author", ""), ", ".join(x for x in (f.get("Publisher"), f.get("Year")) if x),
                    f"Designer: {f['Designer']}" if f.get("Designer") else "", f"Found at: {f['Location']}" if f.get("Location") else "") for _, f, u in p]
        des = [d for d, _ in Counter(f.get("Designer", "") for _, f, _ in p).most_common(12) if d and not re.search(r"(?i)unk|unid|\(", d)]
        pub = [d for d, _ in Counter(f.get("Publisher", "") for _, f, _ in p).most_common(3)]
        und = " and Undated" if len(ys) < len(p) else ""
        post(f"Second Hand Book Covers, {ys[0]}-{ys[-1]}{und}", bl,
             "[Second Hand](https://secondhandbooks.webflow.io/) cover archive, found and captured by Jesse Reed, [Vernacular](https://vernacular.is/), 2024. Covers not public domain.",
             ["second-hand", "jesse-reed"] + des[:4] + pub, "cover")


def src_portrait(t):
    s = t[t.index("This is the **1964 Time"):t.index("Would you like to explore")]
    s = re.sub(r"\[([^\]]*)\]\(https://www\.google[^)]*\)", r"\1", s).replace("_**", "**").replace("**_", "**").strip()
    s = re.sub(r"\n{3,}", "\n\n", "\n".join(re.sub(r"[ \t]+", " ", x).rstrip() for x in s.split("\n"))).replace("## Edition & Design Details", "**Edition & Design Details**")
    post("A Portrait of the Artist as a Young Man: Time Reading Program Edition (1964)",
         [("https://rarebookcellar.cdn.bibliopolis.com/pictures/182319.jpg", s)],
         "cover photograph and edition from [Rare Book Cellar](https://www.rarebookcellar.com/pages/books/182319/james-joyce/a-portrait-of-the-artist-as-a-young-man). Not public domain.",
         ["james-joyce", "a-portrait-of-the-artist-as-a-young-man", "martin-rosenzweig", "time-reading-program", "time-inc", "steve-wolfe"], "cover", ["halftone", "irish-literature"])


TRAVEL = {"13582413": ("The Travellers' Guide to Corfu", "Martin Young"), "cretetravellersg00bowm": ("The Travellers' Guide to Crete", "John Bowman"),
          "crete00bowm": ("The Travellers' Guides: Crete", "John Bowman"), "31191835505": ("The Travelers' Guide to Cyprus", "Hazel Thurston"),
          "elgAAOSwtThnNTNE": ("The Travellers' Guide to Cyprus, back of jacket", "Hazel Thurston"), "uEEAAOSwj9pnNTMh": ("The Travellers' Guide to Cyprus, title page", "Hazel Thurston")}


def src_travellers(t):
    good, q = [], ""
    keep = {"Corfu": ["Martin Young", "by Martin"], "Crete": ["archive", "Free Download"], "x": []}
    for ln in lines(t):
        m = IMG.match(ln)
        if not m:
            if not ln.startswith(("http", "[", "!")) and "Guide" in ln:
                q = ln
            continue
        alt, u = m.group(1), m.group(2)
        name = re.sub(r"\s*\.\.\.$", "", alt)
        ok = re.search(r"CORFU and the other|Crete : |Cyprus|Elba und die Tosk|Kininmonth|Jean Currie|Travellers' Guides \(Jonathan Cape\)|Guide to Tunisia \||travellers' guide: Yugo", alt)
        if not ok:
            why = "stock placeholder image, not the actual cover" if re.search(r"Trvlrs|Goodreads\Z", alt) and "Türkei" not in alt else "search result for a different book or a scenery photo"
            OMITTED.append((u, why + f": {alt}"))
            continue
        good.append((q, block(u, f"**{name}**", f"Search: {q}")))
    fix = ["The Travellers' Guide to Corfu and the other Ionian Islands|Martin Young", "The Travellers' Guide to Crete|John Bowman. Newly revised edition.",
           "The Travellers' Guides: Crete|John Bowman", "The Travelers' Guide to Cyprus|Hazel Thurston. Jacket, photographed upside down in the source.",
           "The Travellers' Guide to Cyprus: back of jacket|Hazel Thurston", "The Travellers' Guide to Cyprus: title pages|Hazel Thurston",
           "Elba und die Toskanischen Inseln|Christopher Serpell, Jeanne Serpell. Kohlhammer Kunst- und Reiseführer.",
           "The Travellers' Guide to Malta & Gozo|Christopher Kininmonth. Newly revised edition.", "The Travellers' Guides: Malta & Gozo|Christopher Kininmonth",
           "The Travellers' Guide to Malta & Gozo: second copy|Christopher Kininmonth", "The Travellers' Guide to Morocco|Christopher Kininmonth",
           "The Travellers' Guide to Morocco: spine|Christopher Kininmonth", "The Travellers' Guide to Morocco: plate, Mountain village|Christopher Kininmonth",
           "The Travellers' Guide to Rhodes & the Dodecanese|Jean Currie", "The Travellers' Guide to Rhodes & the Dodecanese: back of jacket|Jean Currie",
           "Rhodes and the Dodecanese: title page|Jean Currie. With 16 photographs by Cora Pongracz. Jonathan Cape, London, 1972.",
           "The Travellers' Guide to Sicily|Christopher Kininmonth", "The Travellers' Guide to Sicily: map|Christopher Kininmonth",
           "The Travellers' Guide to Sicily: second copy|Christopher Kininmonth", "The Travellers' Guide to Tunisia|Hazel Thurston",
           "The Travellers' Guide to Yugoslavia|Sylvie Nickels. Slovenia, Croatia, Bosnia-Hercegovina, including the Dalmatian Coast."]
    if len(fix) != len(good):
        raise ValueError(f"expected {len(fix)} matching covers, got {len(good)}: {[b[1][:60] for _, b in good]}")
    bl = [(b[0], "**" + f.split("|")[0] + "**  \n" + f.split("|")[1]) for (_, b), f in zip(good, fix)]
    post("The Travellers' Guides", bl, "Jonathan Cape series covers, from image search results (Goodreads, Internet Archive, AbeBooks, eBay and other sellers). Covers not public domain.",
         ["the-travellers-guides", "jonathan-cape", "christopher-kininmonth", "hazel-thurston", "john-bowman", "jean-currie", "sylvie-nickels"], "trav")


# --------------------------------------------------------------------------
# Everything else
# --------------------------------------------------------------------------

def src_theater(t):
    us = list(OrderedDict.fromkeys(m.group(2) for m in IMG.finditer(t)))
    if len(us) != len(DATA["theater"]):
        raise ValueError("theater caption count does not match")
    post("Theater – USA", [block(u, *((lambda a: (f"**{a[0]}**", a[1]))(c.split("|")))) for u, c in zip(us, DATA["theater"])],
         "[The Poster Archive](https://posterarc.org/site/theater-usa/). Late 20th-century posters; not public domain.",
         ["public-theater", "the-normal-heart", "bring-in-da-noise-bring-in-da-funk", "the-rocky-horror-show", "simpatico", "the-caretaker", "the-living-theatre"], "theat")


VP = [("Exhibitions and Life-Size Figures", (1, 31), ["circus-busch", "kaiser-wilhelm-museum", "krefeld", "euch-sportgenossen"], ["exhibition-posters", "musicians", "cycling"]),
      ("Paper Toys and Picture Sheets", (32, 56), ["jumping-jack", "chinesen-spiel", "mont-pelee", "der-tiger"], ["hampelmann", "animals", "birds", "board-games", "cut-outs"]),
      ("Butcher, Bock Beer and Drinking Posters", (57, 77), ["schlachtfest", "bockbier", "gambrinus", "bacchus"], ["beer", "beer-advertising", "butchers", "goats"]),
      ("Coats of Arms, Clubs and Mottoes", (78, 102), ["benedikt-xv", "felix-von-hartmann", "friedrich-ludwig-jahn", "pius-x", "gluck-auf"], ["heraldry", "mottoes", "cycling-clubs", "mining", "carnival"])]


def src_vintage(t):
    us = list(OrderedDict.fromkeys(m.group(2) for m in IMG.finditer(t)))
    if len(us) != len(DATA["vintage"]):
        raise ValueError("vintage caption count does not match")
    for title, (a, b), close, extra in VP:
        bl = []
        for n in [n for n in range(a, b + 1) if n != 28] + ([28] if a == 78 else []):  # 28 = Jahn, gymnasts' motto
            c, _, note = DATA["vintage"][n - 1].partition("|")
            bl.append(block(us[n - 1], c[1:] + "." if c.startswith("=") else f"**{c}**", note))
        close = close + (["c-burckardts-nachf", "r-ackermann"] if a == 32 else [])
        post(f"Vintage Posters 1900-1930s: {title}", bl, "[The Poster Archive](https://posterarc.org/site/vintage-posters-1900-1930s/). Public domain.", close, "imag", extra)


def src_stan(t):
    big = OrderedDict()
    for u in re.findall(r"https://64\.media\.tumblr\.com/\S+", t):
        k = u.split("/")[3]
        m = re.search(r"/s(\d+)x\d+", u)
        w = int(m.group(1)) if m else 0
        USED.add(u)
        if k not in big or w > big[k][0]:
            big[k] = (w, u)
    us = [u for _, u in big.values()]
    if len(us) != len(DATA["stan"]):
        raise ValueError(f"stan: {len(us)} images, {len(DATA['stan'])} captions")
    post("Stan!", [block(u, c + ".") for u, c in zip(us, DATA["stan"])], "[Tumblr](https://www.tumblr.com/); original source not given. Not public domain.",
         ["i-love-la", "rachel-sennott", "off-campus", "di-laurentis", "stan"], "stan")


POPE = [("Residences", (6, 25), [], ["residences", "country-houses", "houses"], ["guy-fairfax-cary", "james-swan-frick", "robert-l-bacon", "george-hewitt-myers"], ["long-island", "baltimore", "washington-dc"]),
        ("Yale University: Campus, Library and Gymnasium", (26, 50), [80, 82, 84], [], ["yale-university", "o-r-eggers", "hillhouse-group", "the-gymnasium", "elm-street"], ["new-haven"]),
        ("Yale University: Hillhouse Group and Art School", (51, 60), [138, 140], [], ["yale-university", "hillhouse-avenue", "hillhouse-group", "the-art-school", "the-observatory"], ["new-haven"]),
        ("Dartmouth College", (61, 70), [162], [], ["dartmouth-college", "hanover-inn", "wheeler-hall"], ["new-hampshire", "hanover"]),
        ("Johns Hopkins University", (71, 76), [184], [], ["johns-hopkins-university", "university-hall", "charles-street"], ["baltimore"])]
FRONT = {80: "Cover, Part Two", 82: "List of plates, Part Two", 84: "Yale University: A Plan for Its Future Building. Illustrations by O. R. Eggers. Title page",
         138: "Cover, Part Three", 140: "List of plates, Part Three", 162: "Dartmouth College: title page", 184: "Johns Hopkins University: title page"}


def pope_plate(n):
    for lo, hi, off in ((38, 76, 26), (86, 134, 34), (142, 160, 40), (164, 182, 42), (186, 196, 44)):
        if lo <= n <= hi and n % 2 == 0:
            return (n - off) // 2


def src_pope(t):
    us = {int(re.search(r"_(\d{4})\.jp2", u).group(1)): u for u in re.findall(r"https://ia\S+BookReaderImages\S+", t)}
    done = set()
    for title, (a, b), front, extra0, close, extra in POPE:
        bl = []
        for n in sorted(us):
            p = pope_plate(n)
            if n in front:
                bl.append(block(us[n], f"**{FRONT[n]}**"))
            elif p and a <= p <= b:
                name, where = DATA["plates"][str(p)].split("|")
                bl.append(block(us[n], f"**Plate {p}: {name}**", where))
            else:
                continue
            done.add(n)
        post(f"The Architecture of John Russell Pope: {title}", bl,
             "*The Architecture of John Russell Pope*, introductory text by Royal Cortissoz, New York, W. Helburn, 1924. Getty Research Institute, via [Internet Archive](https://archive.org/details/gri_33125015609643). Public domain.",
             ["john-russell-pope", "the-architecture-of-john-russell-pope"] + close, "arch", extra0 + extra)
    for n in sorted(set(us) - done):
        OMITTED.append((us[n], "publisher's advertisement" if n in (137, 199) else "blank page back or wrapper"))
        USED.add(us[n])


def src_deanima(t):
    last, d = "", OrderedDict()
    for s in lines(t):
        if s.startswith("http"):
            x = up.unquote(s.split("url=")[1].split("&")[0]) if "_next/image?url=" in s else s
            x = ("https://sourcelibrary.org" + x if x.startswith("/") else x).replace("-card.avif", ".jpg")
            USED.add(s)
            d.setdefault(x, "")
            if last and not d[x]:
                d[x] = last
            last = ""
        else:
            s = re.sub(r"^Reverse Image Search by Google", "", s).strip()
            if s and not re.search(r"Open in new tab|^data:|^Found \d|^Select all", s):
                last = s
    fill = {"69e7934280b52390feb18445/0089": "Ibn Tufayl, Hayy ibn Yaqzan (Epistola Ebn Tophail), 1671: page 65 of the Arabic text",
            "6969262b4fa3b04c6de87333/0280": "Three Books on Life, Book III: page 239, with the marginal note Spiritus alimenta"}
    art, pages = [], []
    for u, cap in d.items():
        if "og-image" in u:
            OMITTED.append((u, "site share image, not an artwork"))
            continue
        cap = cap or next((v for k, v in fill.items() if k in u), "")
        if not cap:
            WARNINGS.append((u, "no caption found"))
        picture = re.search(r"/artwork/|/articles/|69527350ab34727b1f048c2e/0078|69904dd67d19f3f2aac1d49d/0099|69906623ef12272ffdc952c7/0007", u)
        (art if picture else pages).append(block(u, f"**{cap}**"))
    cred = "[Source Library](https://sourcelibrary.org/), Embassy of the Free Mind."
    post("A Page of Aristotle's De Anima in Greek, and Other Pages on the Soul", pages, cred,
         ["aristotle", "de-anima", "tertullian", "three-books-on-life", "roger-bacon", "hayy-ibn-yaqzan", "leviathan"], "phil")
    post("Engravings, Paintings and Drawings from Source Library", art, cred,
         ["melencolia-i", "albrecht-durer", "raphael", "petrus-christus", "leviathan", "kircher", "pamphilian-obelisk"], "phil", ["engraving", "pythagoras", "obelisks", "frontispieces"])


def src_basset(t):
    s = t[t.index("FOLIO'S."):t.index("FINIS")]
    s = re.sub(r"^-{4,}$", "", s, flags=re.M)
    out = ["\n" + f"**{x}**" + "\n" if re.fullmatch(r"(FOLIO|QUARTO|OCTAVO)'S\.", x) else "- " + x for x in lines(s)]
    post("A Catalogue of Some Books Printed for Thomas Basset at the George in Fleet-Street",
         [("https://images.sourcelibrary.org/pages/69ae955b14ec9b78c4cede73/0790.jpg", "\n".join(out).strip())],
         "Thomas Stanley, *The History of Philosophy*, London, Thomas Bassett, Dorman Newman and Thomas Cockerill, 1687 (USTC 3114392). "
         "[Source Library](https://sourcelibrary.org/book/the-history-of-philosophy-complete-edition-1687-stanley), Embassy of the Free Mind. Page scan CC BY-SA 4.0.",
         ["thomas-basset", "thomas-stanley", "the-history-of-philosophy", "fleet-street", "dorman-newman", "thomas-cockerill"], "phil",
         ["booksellers-catalogues", "17th-century-books", "restoration-england", "book-trade", "london-booksellers"])


def src_rawpixel(t):
    pat = re.compile(r"\[!\[([^\]]*)\]\((https://images\.rawpixel\.com/[^)\s]+)\)\s*\]\((https://www\.rawpixel\.com/image/\d+/[^)#\s]*)")
    seen, alice, other = set(), [], []
    for alt, img, page in pat.findall(t):
        if img in seen:
            continue
        seen.add(img)
        name = re.sub(r"^Png ", "", re.sub(r" collage element.*$", "", alt))
        (alice if "Alice" in alt else other).append(block(img, f"**{name}**", link("rawpixel", page)))
    cred = "[rawpixel](https://www.rawpixel.com/search/book%20png). Public domain ([CC0](https://creativecommons.org/publicdomain/zero/1.0/))."
    post("Alice's Adventures in Wonderland: Transparent PNGs", alice, cred,
         ["alices-adventures-in-wonderland", "john-tenniel", "lewis-carroll", "gentleman-dressed-in-paper"], "png", ["childrens-literature"])
    post("Book PNG Images: Pegasus, Fool's Cap, Anatomy and Specimen Book", other, cred,
         ["pegasus", "fools-cap", "sobotta", "human-anatomy", "specimen-book"], "png", ["woodcut", "anatomy"])
    for m in IMG.finditer(t):
        if "assets.rawpixel" in m.group(2):
            OMITTED.append((m.group(2), "commercial template or mockup with no public domain licence" + (f": {m.group(1)}" if m.group(1) else " (second preview)")))


def src_swain(t):
    pat = re.compile(r"\]\((https://artuk\.org/discover/artworks/[^/)\s]+-\d+)/[^)]*\)\s*\n\s*!\[(.*)\]\((https://d3d00\S+?)\)\s*\n\s*(.*)")
    a, b = [], []
    for page, alt, img, cap in pat.findall(t):
        rest = cap[len(alt):] if cap.startswith(alt) else cap
        m = re.match(r"\s*((?:c\.|about |before |after )?1[89]\d\d(?:[–-]\d{2,4})?)?(.*)", rest)
        (a if "Swain" in rest else b).append(block(img, f"**{alt}**", ", ".join(x for x in (m.group(2).strip(), m.group(1)) if x), link("Art UK", page)))
    cred = "[Art UK](https://artuk.org/discover/artworks/view_as/grid/search/actor:lawson-francis-wilfred-18421935). Collection named on each linked page; most are at the Ashmolean Museum, Oxford. Public domain."
    post("Joseph Swain and Francis Wilfred Lawson", a, cred, ["joseph-swain", "francis-wilfred-lawson"], "wood")
    post("Francis Wilfred Lawson Illustrations", b, cred, ["francis-wilfred-lawson", "dalziel-brothers" if any("Dalziel" in x[1] for x in b) else ""], "wood")


def src_penfield(t):
    pat = re.compile(r"!\[\]\(https://thumb\.wikimedia\.org/wikipedia/commons/thumb/(\w/\w\w)/([^/]+)/([^)]+)\)\][^\n]*\n+\s*\[([^\]]*)\]\(((?:[^\s\\)]|\\.)+)[^\n]*?\)([\d,]+ × [\d,]+)")
    pos, mag = [], []
    for h, f, thumb, name, page, dims in pat.findall(t):
        USED.add(f"https://thumb.wikimedia.org/wikipedia/commons/thumb/{h}/{f}/{thumb}")
        n = re.sub(r"\.(jpe?g|png|tiff?)$", "", name)
        n = re.sub(r" - affiche.*| - DPLA.*| LCCN\d+| - \d{8,}| \(\d{8,}\)$|\(IA \w+\) ", "", n)
        n = re.sub(r"\(page (\d+) crop\)", r"page \1", n)
        page = page.replace("\\", "")
        b = block(f"https://upload.wikimedia.org/wikipedia/commons/{h}/{f}", f"**{n}**", f"Edward Penfield. {dims} pixels.", link("Wikimedia Commons", up.quote(page, safe=":/%")))
        (pos if re.search(r"Posters in miniature|affiche|Harper", name) else mag).append(b)
    cred = "[Wikimedia Commons, Illustrations by Edward Penfield](https://commons.wikimedia.org/wiki/Category:Illustrations_by_Edward_Penfield). Public domain."
    post("Edward Penfield: Harper's Posters and Posters in Miniature", pos, cred, ["edward-penfield", "harpers", "posters-in-miniature", "three-gringos", "harpers-christmas"], "poster")
    post("Edward Penfield: Collier's Covers and Other Illustrations", mag, cred, ["edward-penfield", "colliers", "ainslees-magazine", "pierce-arrow", "the-popular-magazine", "george-ade"], "poster")


def src_patch(t):
    s = t[t.index("This emblem is"):t.index("Would you like to explore more")]
    s = re.sub(r"\s*\[\d+(?:, \d+)*\]", "", s).replace("## Key", "**Key").replace("Patch:\n", "Patch:**\n")
    s = re.sub(r"^- The Roman Numerals.*$", "- The Roman Numerals (IX and XI): 9 and 11. Paglen notes the same numerals appear on other patches of the program.", s, flags=re.M)
    s = "\n".join(re.sub(r"[ \t]+", " ", x).rstrip() for x in s.split("\n")).strip()
    post("Alone and Unafraid: Desert Prowler Patch",
         [("https://biblioklept.org/wp-content/uploads/2010/11/alone.jpg", s + "\n\nPaglen links the patch to the Lockheed Martin Desert Prowler UAV program, first flown December 13, 2005, and reads the 5+1 stars as Groom Lake.")],
         "Trevor Paglen, *I Could Tell You But Then You Would Have to Be Destroyed by Me*, via [Biblioklept](https://biblioklept.org/2010/11/03/alone-and-unafraid-a-sample-from-trevor-paglens-book-about-black-op-patches-i-could-tell-you-but-then-you-would-have-to-be-destroyed-by-me/).",
         ["alone-and-unafraid", "desert-prowler", "trevor-paglen", "i-could-tell-you-but-then-you-would-have-to-be-destroyed-by-me"], "patch")


def src_pantographia(t):
    t = body(t)
    head = next(x for x in lines(t) if x.startswith("Edmund Fry"))
    paras = [clean(x) for x in lines(t[t.index("There's a radical"):t.index("Text by [Hunter")]) if clean(x)]
    rel = re.findall(r"!\[([^\]]*)\]\((https://pdr-assets\.b-cdn\.net/collections/\S+?)\)\s*\]\((\S+?)\)", t)
    bl = [("https://archive.org/download/b28757002/page/n7.jpg", "\n\n".join([f"**{clean(head)}**"] + paras))]
    post("Pantographia: A Specimen Book of All the Alphabets Known on Earth (1799)", bl,
         "Text by [Hunter Dukes](https://publicdomainreview.org/contributor/hunter-dukes/), [The Public Domain Review](https://publicdomainreview.org/collection/pantographia/), October 10, 2023. "
         "Image: [Internet Archive / Wellcome Collection](https://archive.org/details/b28757002/page/n7/mode/2up). Public domain.",
         ["pantographia", "edmund-fry", "johanna-drucker", "hunter-dukes", "rosetta-stone"], "alpha")
    post("Alphabets, Letters and Speech: Related Collections", [block(i, f"**{a}**", link("The Public Domain Review", u)) for a, i, u in rel],
         "[The Public Domain Review](https://publicdomainreview.org/collection/pantographia/). Public domain.",
         [re.sub(r"\s*\(.*", "", a) for a, _, _ in rel], "alpha")


def src_minis(t):
    bl = []
    for c in re.split(r"\n- (?=\[!\[)", t)[1:]:
        m = re.match(r"\[!\[.*?\]\((\S+?)\)\]\((\S+?)\)", c)
        ls = [x for x in lines(c)[1:] if not re.search(r"^\$|Shipping|Add to Cart|Change Currency|More info|^!\[", x)]
        bl.append(block(m.group(1), f"**{ls[0]}**", *ls[1:], link("The Public Domain Review", m.group(2))))
    b = re.search(r"!\[(Covers from the Bundle)\]\((\S+?)\)", t)
    bl.append(block(b.group(2), "**Covers from the Bundle**", "PDR Press Minis #001–003."))
    post("PDR Press Minis: Pocket-Sized Books", bl, "[The Public Domain Review](https://publicdomainreview.org/product/mini-1-overture/). Texts public domain; cover designs are PDR Press's.",
         ["pdr-press", "pdr-press-minis", "marcel-proust", "swanns-way", "passing-english", "may-sinclair", "uncanny-stories"], "minis", (),
         "Beautifully produced, pocket-sized editions of public domain texts. Complete works and excerpts, from lesser-known voices to fresh angles on the classics.")


def src_indie(t):
    sec = t[t.index("# keysklubhouse"):]
    pat = re.compile(r"^- \[([^\]]*)\]\((https://keysklubhouse\.com/pics/\S+?\.(?:png|gif))\)\s(?:pixel )?art by the \w+\s\[([^\]]*)\]\((\S+?)\)", re.M)
    arts = pat.findall(sec)
    post("Key's Klubhouse: Character and Pixel Art", [block(u, f"**{n}**", f"Art by {link(a, p)}") for n, u, a, p in arts],
         "[Key's Klubhouse](https://keysklubhouse.com/). Artists' own work; not public domain.", ["keys-klubhouse"] + [a for _, _, a, _ in arts], "web")
    for m in IMG.finditer(t):
        if m.group(2).startswith("http"):
            OMITTED.append((m.group(2), "site button, badge, album art or page graphic, not an artwork" + (f": {m.group(1)}" if m.group(1) else "")))


SOURCES = [  # filename fragment, parser (None = left out), reason
    ("Panto", src_pantographia, ""), ("102,726", src_books, ""), ("149 Free", src_hypnerotomachia, ""), ("1960s", src_1960s, ""),
    ("A Catalogue of some", src_basset, ""), ("A page of Aristotle", src_deanima, ""), ("Adam And Eve", src_debry, ""), ("Book PNG", src_rawpixel, ""),
    ("Design Themes", src_themes, ""), ("Design-Focused", src_portrait, ""), ("Edward Gorey", src_gorey, ""),
    ("Explore by subject", None, "shop and subject link list, no artworks"), ("Harper Perennial", src_harper, ""), ("Joseph Swain", src_swain, ""),
    ("LifeAndWorks", src_confucius, ""), ("Magazines and pub", src_magazines, ""), ("Magic by Return", src_magic, ""), ("Media in category", src_penfield, ""),
    ("Oxford World", src_oxford, ""), ("Rawpixel's internal", None, "technical note about a search endpoint, no artworks"),
    ("Search results for", None, "Wikisource search results, text links only"), ("The Design Reviewed", src_drcollection, ""),
    ("The Emancipatory", src_sexmagician, ""), ("The Middle Ages", src_middleages, ""), ("The Travellers", src_travellers, ""),
    ("Theater", src_theater, ""), ("Vintage Posters", src_vintage, ""), ("alone-unafraid", src_patch, ""), ("archive direct", src_pope, ""),
    ("book-cover-design", src_secondhand, ""), ("index → format", None, "an index of formats, no artworks"), ("indie surf", src_indie, ""),
    ("new art", src_newart, ""), ("pocket-sized", src_minis, ""), ("stan!", src_stan, ""),
]


def section(f, head, items):
    f.write(f"\n{head} ({len(items)})\n" + "-" * 60 + "\n")
    for a, b in items or []:
        f.write(f"{a}\n    {b}\n")
    if not items:
        f.write("(none)\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--vam", type=Path, help="folder of V&A API records named O123.json")
    ap.add_argument("--larger", type=Path, help="TSV: url, larger url")
    a = ap.parse_args()
    start = datetime.now()
    if a.vam:
        for f in a.vam.glob("O*.json"):
            VAM[f.stem] = json.loads(f.read_text(encoding="utf-8")).get("record", {})
    if a.larger:
        for ln in a.larger.read_text(encoding="utf-8").splitlines():
            k, v = ln.split("\t")
            if k not in LARGER or "-xl." in v:
                LARGER[k] = v
    written, skipped, errors = [], [], []
    left = {f.name: f for f in sorted(a.input.glob("*.md"))}
    for frag, fn, why in SOURCES:
        f = next((x for n, x in left.items() if frag.lower() in unicodedata.normalize("NFC", n).lower()), None)
        if not f:
            errors.append((frag, "no source file matches this name"))
            continue
        del left[f.name]
        if fn is None:
            skipped.append((f.name, why))
            continue
        n0, o0 = len(POSTS), len(OMITTED)
        try:
            t = f.read_text(encoding="utf-8").replace("\r", "")
            fn(t)
            known = {u for u, _ in OMITTED[o0:]}
            for m in IMG.finditer(t):
                u = m.group(2)
                if u.startswith("http") and u not in USED and u not in known:
                    known.add(u)
                    OMITTED.append((u, f"site logo, navigation or related-content image in {f.name}" + (f": {m.group(1)}" if m.group(1) else "")))
            for p in POSTS[n0:]:
                p["source"] = f.name
        except Exception as e:  # one bad source never stops the run
            del POSTS[n0:]
            errors.append((f.name, f"{type(e).__name__}: {e}"))
    for n in left:
        errors.append((n, "no parser for this source"))

    a.output.mkdir(parents=True, exist_ok=True)
    zp, names = a.output / "tumblr-art-posts.zip", set()
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for p in POSTS:
            n = slug(p["title"])[:120].strip("-") + ".md"
            if n in names:
                errors.append((n, "duplicate file name, not written"))
                continue
            names.add(n)
            if len(p["blocks"]) > MAX_IMAGES:
                WARNINGS.append((n, f"{len(p['blocks'])} images, over the limit of {MAX_IMAGES}"))
            z.writestr(n, render(p))
            written.append((n, f"{len(p['blocks'])} images, from {p['source']}"))
    om = OrderedDict()
    for u, why in OMITTED:
        kind, _, name = why.partition(": ")
        om.setdefault(kind, OrderedDict())[u] = name
    with open(a.output / "omitted.md", "w", encoding="utf-8") as f:
        f.write("# Left out of the Tumblr zip\n\n## Whole source files\n\n" + "".join(f"- {n}: {w}\n" for n, w in skipped))
        for kind, us in om.items():
            f.write(f"\n## {kind[0].upper() + kind[1:]} ({len(us)})\n\n" + "".join(f"- {u}{' (' + n + ')' if n else ''}\n" for u, n in us.items()))

    end = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    with open(log, "x", encoding="utf-8") as f:
        f.write(f"Run started : {start:%Y-%m-%d %H:%M:%S}\nRun finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).total_seconds():.1f}s)\nInput : {a.input}\nOutput: {zp}\n\nSUMMARY\n")
        f.write(f"  Source files        : {len(SOURCES)}\n  Posts written       : {len(written)}\n  Images in posts     : {sum(len(p['blocks']) for p in POSTS)}\n"
                f"  Already done        : 0\n  Skipped on purpose  : {len(skipped)} files, {sum(map(len, om.values()))} images (see omitted.md)\n  Errors              : {len(errors)}\n  Warnings            : {len(WARNINGS)}\n")
        section(f, "SUCCESSFUL: WRITTEN", written)
        section(f, "SKIPPED ON PURPOSE: no artworks", skipped)
        section(f, "ERRORS", errors)
        section(f, "WARNINGS", WARNINGS)
        section(f, "TAGS DROPPED: NOT NAMED IN THE POST", DROPPED)
    print(f"{len(written)} posts, {len(errors)} errors, {len(WARNINGS)} warnings -> {zp}\nLog: {log.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
