#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["xlsxwriter"]
# ///
"""
social_batches_to_xlsx.py - Firecrawl batch exports of social posts -> one tidy workbook per platform.

What it does:
- Reads every *.json batch export (firecrawl_batch_export, format "json") in a
  folder. Handles the TikTok, X, Instagram, Reddit, YouTube and Pinterest tools
  of the scrapecreators and anyapi providers.
- Merges the pages, drops duplicates by comment ID, and keeps the preview
  replies that TikTok and Instagram nest inside other comments.
- Writes tiktok.xlsx, x.xlsx and instagram-reddit-youtube-pinterest.xlsx. IDs
  and text are stored as text, so Google Sheets does not round long IDs or turn
  a comment that starts with "=" or "+" into a formula.
- Writes index.md (every post: saved count against the count the site shows)
  and not-scraped.md (links in the notes that were not fetched, and failures).
- Makes no network requests and never changes the input files.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/firecrawl/social_batches_to_xlsx.py exports/ --out out/
    uv run scripts/firecrawl/social_batches_to_xlsx.py exports/ --out out/ --notes notes.md
    uv run scripts/firecrawl/social_batches_to_xlsx.py exports/ --out out/ --notes notes.md --resolved resolved.txt

--notes    Markdown or text files the links came from; used for not-scraped.md.
--resolved lines of "<short link> <http status> <final URL>", so a short link
           counts as scraped when its final URL was.
"""

import argparse
import html
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import xlsxwriter

CELL_LIMIT = 32767  # most characters an .xlsx cell can hold
SOCIAL_RE = re.compile(
    r"(^|\.)(tiktok\.(com|me)|x\.com|twitter\.com|instagram\.com|reddit\.com|redd\.it|youtube\.com|"
    r"youtu\.be|pin\.it|pinterest\.com|threads\.\w+|t\.co|facebook\.com|bsky\.app|soundcloud\.com)$")
URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")

TT_VIDEO = ["video_id", "video_url", "caption", "comments_shown_by_tiktok", "top_level_saved", "replies_saved",
            "replies_existing_under_saved", "status", "saved_links"]
TT_COMMENT = ["video_id", "username", "display_name", "comment", "likes", "replies", "posted_utc", "comment_id",
              "image_urls", "video_url"]
TT_REPLY = ["video_id", "parent_comment_id", "parent_comment", "replying_to", "username", "display_name", "reply",
            "likes", "posted_utc", "reply_id", "image_urls", "video_url"]
X_POST = ["post_id", "username", "display_name", "text", "posted_utc", "likes", "replies_shown", "replies_saved",
          "reposts", "quotes", "bookmarks", "views", "links", "media_urls", "quoted_post", "status", "post_url"]
X_REPLY = ["on_post_id", "username", "display_name", "reply", "likes", "replies", "reposts", "views", "posted_utc",
           "reply_id", "reply_url", "on_post_url"]
X_THREAD = ["thread_id", "position", "username", "text", "likes", "replies", "reposts", "views", "posted_utc",
            "media_urls", "post_url"]
O_POST = ["platform", "post_id", "author", "title_or_caption", "posted_utc", "likes", "comments_shown",
          "comments_saved", "media_url", "status", "post_url"]
O_COMMENT = ["platform", "post_id", "username", "comment", "likes", "replies", "posted", "comment_id",
             "parent_comment_id", "post_url"]


def utc(value):
    """Unix seconds -> 'YYYY-MM-DD HH:MM:SS'; anything else is returned as text."""
    if isinstance(value, (int, float)) and value:
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return str(value or "")


def dig(obj, *keys, default=None):
    for key in keys:
        if isinstance(obj, dict):
            obj = obj.get(key)
        elif isinstance(obj, list) and isinstance(key, int) and key < len(obj):
            obj = obj[key]
        else:
            return default
    return default if obj is None else obj


class Store:
    """Everything found in the exports, keyed by ID so pages can overlap."""

    def __init__(self):
        self.tt, self.tt_comments, self.tt_replies = {}, {}, {}
        self.x, self.x_replies, self.x_threads = {}, {}, {}
        self.other, self.other_comments = {}, {}
        self.notes = []  # (input, detail) warnings

    def video(self, url):
        vid = url.rstrip("/").split("/")[-1]
        return self.tt.setdefault(vid, {"id": vid, "url": url, "caption": "", "total": 0, "more": {}, "errors": []})

    def post(self, url):
        pid = re.search(r"/status/(\d+)", url).group(1)
        return self.x.setdefault(pid, {"id": pid, "url": url, "data": None, "pages": 0, "more": False, "errors": []})

    def item(self, platform, url):
        return self.other.setdefault(url, {"platform": platform, "url": url, "row": {}, "more": False, "errors": []})

    # ---- TikTok
    def tt_add(self, video, comment):
        parent = str(comment.get("reply_id") or "0")
        video["caption"] = video["caption"] or dig(comment, "share_info", "title", default="")
        images = [dig(i, "origin_url", "url_list", 0) for i in comment.get("image_list") or []]
        sticker = dig(comment, "cmt_sticker_struct", "static_url", default={})
        images += [dig(size, "url_list", 0) for size in list(sticker.values())[:1]]
        row = {
            "video": video["id"], "user": dig(comment, "user", "unique_id", default=""),
            "name": dig(comment, "user", "nickname", default=""), "text": comment.get("text") or "",
            "likes": comment.get("digg_count") or 0, "replies": comment.get("reply_comment_total") or 0,
            "time": utc(comment.get("create_time")), "id": str(comment["cid"]), "parent": parent,
            "to": comment.get("reply_to_username") or "",
            "images": " ".join(filter(None, images)),
        }
        (self.tt_comments if parent == "0" else self.tt_replies).setdefault(row["id"], row)
        for nested in comment.get("reply_comment") or []:
            self.tt_add(video, nested)

    def tiktok_comments(self, args, data):
        video = self.video(args["url"])
        video["total"] = max(video["total"], data.get("total") or 0)
        video["more"][args.get("cursor") or 0] = bool(data.get("has_more"))
        for comment in data.get("comments") or []:
            self.tt_add(video, comment)

    def tiktok_replies(self, args, data):
        video = self.video(args["url"])
        for comment in data.get("comments") or []:
            self.tt_add(video, comment)

    # ---- X
    def x_post(self, args, data):
        self.post(args["url"])["data"] = data

    def x_reply_page(self, args, data):
        post = self.post(args["url"])
        post["pages"] += 1
        body = dig(data, "output", "data", default={})
        page = body if "items" in body else data
        post["more"] = bool(page.get("nextCursor") or data.get("nextCursor"))
        for item in page.get("items") or []:
            self.x_replies.setdefault((post["id"], item["id"]), item)

    def x_thread(self, args, data):
        body = dig(data, "output", "data", default={})
        pid = self.post(args["url"])["id"]
        self.x_threads[pid] = body

    # ---- Instagram, Reddit, YouTube, Pinterest
    def add_other(self, url, platform, cid, **row):
        self.other_comments.setdefault((url, str(cid)), {"platform": platform, "url": url, "id": str(cid), **row})

    def ig_post(self, args, data):
        item, media = self.item("Instagram", args["url"]), dig(data, "data", "xdt_shortcode_media", default={})
        caption = dig(media, "edge_media_to_caption", "edges", 0, "node", "text", default="")
        item["row"] = {"id": media.get("shortcode"), "author": dig(media, "owner", "username"), "title": caption,
                       "time": utc(media.get("taken_at_timestamp")),
                       "likes": dig(media, "edge_media_preview_like", "count"), "shown": media.get("comment_count"),
                       "media": media.get("video_url") or media.get("display_url")}

        def walk(edges, parent):
            for edge in edges or []:
                node = edge["node"]
                kids = dig(node, "edge_threaded_comments", default={})
                created = node.get("created_at")
                self.add_other(args["url"], "Instagram", node["id"], user=dig(node, "owner", "username"),
                               text=node.get("text"), likes=dig(node, "edge_liked_by", "count"),
                               replies=kids.get("count"), parent=parent,
                               time=utc(int(created)) if str(created).isdigit() else utc(created))
                walk(kids.get("edges"), node["id"])

        self._later = getattr(self, "_later", [])
        # After the comment pages, whose fields are fuller.
        self._later.append(lambda: walk(dig(media, "edge_media_to_parent_comment", "edges"), ""))

    def ig_comments(self, args, data):
        item = self.item("Instagram", args["url"])
        item["more"] = bool(data.get("cursor")) and bool(data.get("comments"))
        for c in data.get("comments") or []:
            self.add_other(args["url"], "Instagram", c["id"], user=dig(c, "user", "username"), text=c.get("text"),
                           likes=c.get("comment_like_count"), replies=c.get("child_comment_count"), parent="",
                           time=(c.get("created_at") or "")[:19].replace("T", " "))

    def reddit(self, args, data):
        item, post = self.item("Reddit", args["url"]), data.get("post")
        item["more"] = bool(dig(data, "more", "has_more"))
        if post:
            body = "\n\n".join(filter(None, (post.get("title"), post.get("selftext"))))
            item["row"] = {"id": post["id"], "author": post.get("author"), "title": body,
                           "time": utc(post.get("created_utc")), "likes": post.get("score"),
                           "shown": post.get("num_comments"), "media": post.get("url")}

        def walk(comments, parent):
            for c in comments or []:
                kids = dig(c, "replies", "items", default=[])
                item["more"] = item["more"] or bool(dig(c, "replies", "more", "has_more"))
                self.add_other(args["url"], "Reddit", c["id"], user=c.get("author"), text=c.get("body"),
                               likes=c.get("score"), replies=len(kids), parent=parent, time=utc(c.get("created_utc")))
                walk(kids, c["id"])

        walk(data.get("comments"), "")

    def yt_video(self, args, data):
        self.item("YouTube", args["url"])["row"] = {
            "id": data.get("id"), "author": dig(data, "channel", "title"),
            "title": "\n\n".join(filter(None, (data.get("title"), data.get("description")))),
            "time": data.get("publishDate"), "likes": data.get("likeCountInt"), "shown": data.get("commentCountInt"),
            "media": data.get("thumbnail")}

    def yt_comments(self, args, data):
        self.item("YouTube", args["url"])["more"] = bool(data.get("continuationToken"))
        for c in data.get("comments") or []:
            self.add_other(args["url"], "YouTube", c["id"], user=dig(c, "author", "name"), text=c.get("content"),
                           likes=dig(c, "engagement", "likes"), replies=dig(c, "engagement", "replies"), parent="",
                           time=f"{c.get('publishedTimeText') or ''}")

    def pin(self, args, data):
        self.item("Pinterest", args["url"])["row"] = {
            "id": data.get("entityId"), "author": dig(data, "pinner", "username"),
            "title": data.get("gridTitle") or data.get("title"), "time": data.get("createdAt"),
            "likes": data.get("totalReactionCount"), "shown": None, "media": dig(data, "images_orig", "url")}


HANDLERS = {
    "tiktok/video-comments": Store.tiktok_comments, "tiktok/comment-replies": Store.tiktok_replies,
    "x/post": Store.x_post, "twitter/replies": Store.x_reply_page, "twitter/thread": Store.x_thread,
    "instagram/post": Store.ig_post, "instagram/post-comments": Store.ig_comments,
    "reddit/post-comments": Store.reddit, "youtube/video": Store.yt_video,
    "youtube/video-comments": Store.yt_comments, "pinterest/pin": Store.pin,
}


def record_error(store, op):
    url, tool, code = op["input"]["args"]["url"], op["input"]["tool"], op.get("errorCode") or op["status"]
    if "tiktok.com" in url:
        store.video(url)["errors"].append(code)
    elif "/status/" in url:
        if tool == "x/post":
            store.post(url)["errors"].append(code)
    else:
        store.item(tool.split("/")[0].title(), url)["errors"].append(code)


def load(folder, store):
    done, errors, skipped, credits = [], [], [], 0
    ops = []
    for path in sorted(folder.glob("*.json")):
        try:
            for op in json.loads(path.read_text(encoding="utf-8"))["ops"]:
                ops.append((path.name, op))
        except (ValueError, KeyError, TypeError) as exc:
            errors.append((path.name, f"not a batch export: {exc!r}"))
    ops.sort(key=lambda pair: str(pair[1].get("completedAt") or ""))  # so the last page decides "more"
    for name, op in ops:
        label = f"{dig(op, 'input', 'tool')} {dig(op, 'input', 'args', 'url')}"
        credits += op.get("billedCredits") or 0
        handler = HANDLERS.get(dig(op, "input", "tool"))
        if not handler:
            skipped.append((label, f"{name}: no handler for this tool"))
            continue
        try:
            if op["status"] != "completed":
                record_error(store, op)
                errors.append((label, f"{name}: {op.get('errorCode') or op['status']}"))
                continue
            handler(store, op["input"]["args"], op["result"]["results"][0]["data"])
            done.append((label, name))
        except Exception as exc:  # one bad item never stops the run
            errors.append((label, f"{name}: {exc!r}"))
    for job in getattr(store, "_later", []):
        job()
    return done, errors, skipped, credits


# ---- rows

def tiktok_rows(s, links):
    top, rep, existing = Counter(), Counter(), Counter()
    for c in s.tt_comments.values():
        top[c["video"]] += 1
        existing[c["video"]] += c["replies"]
    for r in s.tt_replies.values():
        rep[r["video"]] += 1
    videos = []
    for v in sorted(s.tt.values(), key=lambda v: -v["total"]):
        if top[v["id"]]:
            last = max(v["more"])
            status = "more pages left" if v["more"][last] else "all top-level comments TikTok returned"
        elif v["more"]:
            status = "no comments returned"
        else:
            status = "failed: " + v["errors"][-1]
        v["status"] = status
        videos.append([v["id"], v["url"], v["caption"], v["total"], top[v["id"]], rep[v["id"]], existing[v["id"]],
                       status, " ".join(links.get(v["id"], []))])
    order = {row[0]: n for n, row in enumerate(videos)}
    comments = [[c["video"], c["user"], c["name"], c["text"], c["likes"], c["replies"], c["time"], c["id"],
                 c["images"], s.tt[c["video"]]["url"]]
                for c in sorted(s.tt_comments.values(), key=lambda c: (order[c["video"]], -c["likes"], c["id"]))]
    replies = [[r["video"], r["parent"], dig(s.tt_comments, r["parent"], "text", default=""), r["to"], r["user"],
                r["name"], r["text"], r["likes"], r["time"], r["id"], r["images"], s.tt[r["video"]]["url"]]
               for r in sorted(s.tt_replies.values(), key=lambda r: (order[r["video"]], r["parent"], r["time"]))]
    return videos, comments, replies


def tweet_text(data):
    text = dig(data, "note_tweet", "note_tweet_results", "result", "text") or dig(data, "legacy", "full_text", default="")
    return html.unescape(text)  # X sends "&" as "&amp;"


def x_rows(s):
    saved = Counter(pid for pid, _ in s.x_replies)
    posts = []
    for p in sorted(s.x.values(), key=lambda p: int(p["id"])):
        d = p["data"]
        if not d:
            p["status"] = "failed: " + (p["errors"][-1] if p["errors"] else "post not fetched")
            posts.append([p["id"], p["url"].split("/")[3], "", "", "", None, None, saved[p["id"]], None, None, None, None,
                          "", "", "", p["status"], p["url"]])
            continue
        leg, user = d["legacy"], dig(d, "core", "user_results", "result", "core", default={})
        ents = (leg.get("entities") or {}).get("urls") or []
        ents += dig(d, "note_tweet", "note_tweet_results", "result", "entity_set", "urls", default=[])
        media = dig(leg, "extended_entities", "media") or dig(leg, "entities", "media", default=[])
        q = dig(d, "quoted_status_result", "result", default={})
        q = q.get("tweet", q)
        quoted = ""
        if q.get("rest_id"):
            handle = dig(q, "core", "user_results", "result", "core", "screen_name", default="i")
            quoted = f"{tweet_text(q)}\nhttps://x.com/{handle}/status/{q['rest_id']}"
        views = dig(d, "views", "count")
        shown = leg.get("reply_count")
        if not p["pages"]:
            status = "post saved; replies not fetched" if shown else "post saved; no replies"
        else:
            status = "post saved; more reply pages left" if p["more"] else "post saved; all replies X returned"
        p["status"] = status
        posts.append([p["id"], user.get("screen_name"), user.get("name"), tweet_text(d),
                      datetime.strptime(leg["created_at"], "%a %b %d %H:%M:%S %z %Y").strftime("%Y-%m-%d %H:%M:%S"),
                      leg.get("favorite_count"), shown, saved[p["id"]], leg.get("retweet_count"),
                      leg.get("quote_count"), leg.get("bookmark_count"), int(views) if views else None,
                      " ".join(dict.fromkeys(e["expanded_url"] for e in ents if e.get("expanded_url"))),
                      " ".join(m["media_url_https"] for m in media), quoted, status, p["url"]])
    replies = [[pid, i.get("authorHandle"), i.get("authorName"), i.get("text"), i.get("likeCount"), i.get("replyCount"),
                i.get("repostCount"), i.get("viewCount"), utc(i.get("createdUtc")), i["id"],
                i.get("url"), s.x[pid]["url"]]
               for (pid, _), i in sorted(s.x_replies.items(), key=lambda kv: (int(kv[0][0]), -(kv[1].get("likeCount") or 0)))]
    threads = [[pid, n, t.get("authorHandle"), t.get("text"), t.get("likeCount"), t.get("replyCount"),
                t.get("repostCount"), t.get("viewCount"), utc(t.get("createdUtc")),
                " ".join(m.get("videoUrl") or m.get("url") or "" for m in t.get("media") or []), t.get("url")]
               for pid, body in s.x_threads.items() for n, t in enumerate(body.get("tweets") or [], 1)]
    return posts, replies, threads


def other_rows(s):
    saved = Counter(url for url, _ in s.other_comments)
    posts = []
    for p in sorted(s.other.values(), key=lambda p: (p["platform"], p["url"])):
        r = p["row"]
        if not r and not saved[p["url"]]:
            p["status"] = "failed: " + (p["errors"][-1] if p["errors"] else "nothing returned")
        else:
            p["status"] = "saved; more comments left" if p["more"] else "saved; all comments returned"
            if p["platform"] == "Pinterest":
                p["status"] = "saved; pin details only"
        posts.append([p["platform"], r.get("id"), r.get("author"), r.get("title"), r.get("time"), r.get("likes"),
                      r.get("shown"), saved[p["url"]], r.get("media"), p["status"], p["url"]])
    comments = [[c["platform"], dig(s.other[c["url"]], "row", "id"), c["user"], c["text"], c["likes"], c["replies"],
                 c["time"], c["id"], c["parent"], c["url"]] for c in s.other_comments.values()]
    comments.sort(key=lambda c: (c[0], c[-1]))
    return posts, comments


# ---- output

WIDE = {"comment", "reply", "text", "caption", "title_or_caption", "parent_comment", "quoted_post"}


def workbook(path, tabs, warnings):
    book = xlsxwriter.Workbook(str(path), {"strings_to_formulas": False, "strings_to_urls": False,
                                           "strings_to_numbers": False})
    head, wrap = book.add_format({"bold": True, "bg_color": "#EEEEEE"}), book.add_format({"text_wrap": True, "valign": "top"})
    plain = book.add_format({"valign": "top"})
    for name, columns, rows in tabs:
        sheet = book.add_worksheet(name)
        sheet.freeze_panes(1, 0)
        sheet.autofilter(0, 0, len(rows), len(columns) - 1)
        for c, column in enumerate(columns):
            sheet.write_string(0, c, column, head)
            sheet.set_column(c, c, 70 if column in WIDE else 22)
        for r, row in enumerate(rows, 1):
            for c, value in enumerate(row):
                fmt = wrap if columns[c] in WIDE else plain
                if value is None or value == "":
                    continue
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    sheet.write_number(r, c, value, fmt)
                    continue
                text = str(value).replace("\r\n", "\n").replace("\r", "\n")
                if len(text) > CELL_LIMIT:
                    warnings.append((f"{path.name} / {name} row {r + 1}", f"{columns[c]} cut at {CELL_LIMIT} characters"))
                    text = text[:CELL_LIMIT]
                sheet.write_string(r, c, text, fmt)
    book.close()


def cell(text, limit=90):
    text = re.sub(r"\s+", " ", str(text or "")).replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def write_index(path, tt, x, other):
    videos, comments, replies = tt
    posts, xreplies, threads = x
    oposts, ocomments = other
    lines = ["# Firecrawl scrape index", "",
             f"- TikTok: {len(comments):,} comments and {len(replies):,} replies from "
             f"{sum(1 for v in videos if v[4]):,} of {len(videos):,} posts",
             f"- X: {sum(1 for p in posts if not p[15].startswith('failed')):,} of {len(posts):,} posts, "
             f"{len(xreplies):,} replies, {len(threads):,} posts in {len({t[0] for t in threads})} threads",
             f"- Instagram, Reddit, YouTube, Pinterest: {len(oposts):,} posts, {len(ocomments):,} comments", "",
             "\"Shown\" is the site's own counter. It includes replies, and hidden or deleted comments, so it is "
             "often higher than what can be saved.", "",
             "## TikTok", "", "| Post | Caption | Shown | Comments saved | Replies saved | Status |",
             "|---|---|--:|--:|--:|---|"]
    lines += [f"| [{v[0]}]({v[1]}) | {cell(v[2])} | {v[3]:,} | {v[4]:,} | {v[5]:,} | {v[7]} |" for v in videos]
    lines += ["", "## X", "", "| Post | Text | Replies shown | Replies saved | Status |", "|---|---|--:|--:|---|"]
    lines += [f"| [@{p[1]}]({p[16]}) | {cell(p[3])} | {'' if p[6] is None else format(p[6], ',')} | {p[7]:,} | {p[15]} |"
              for p in posts]
    lines += ["", "## Instagram, Reddit, YouTube, Pinterest", "",
              "| Post | Title or caption | Comments shown | Saved | Status |", "|---|---|--:|--:|---|"]
    lines += [f"| [{p[0]} {p[1] or ''}]({p[10]}) | {cell(p[3])} | {'' if p[6] is None else format(p[6], ',')} | "
              f"{p[7]:,} | {p[9]} |" for p in oposts]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def key_of(url):
    """What identifies a post, whichever form its link takes."""
    url = url.split("?")[0] if "watch?v=" not in url else url
    for pattern in (r"/status/(\d+)", r"/(?:video|photo)/(\d+)", r"instagram\.com/(?:p|reel)/([\w-]+)",
                    r"/comments/(\w+)", r"[?&]v=([\w-]{11})", r"/pin/(\d+)"):
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/").lower()


def reason(url):
    bare = re.sub(r"^https?://(www\.)?", "", url.split("?")[0]).rstrip("/")
    if re.match(r"(x|twitter)\.com/(explore|tos|privacy|search|home|i)\b", bare):
        return "X menu, help and tool pages picked up by copy and paste"
    if re.fullmatch(r"tiktok\.com/@[^/]+", bare) or re.fullmatch(r"(x|twitter|instagram)\.com/\w[\w.]*", bare):
        return "Profile links (no single post to take comments from)"
    if re.match(r"((help|support|business)\.)?(x|twitter)\.com", bare):
        return "X menu, help and tool pages picked up by copy and paste"
    return "Other links with no comments tool, or not requested"


def write_not_scraped(path, notes, resolved, s):
    """Every social link in the notes is either a fetched post or listed here."""
    found = {}
    for note in notes:
        for url in URL_RE.findall(note.read_text(encoding="utf-8")):
            url = url.rstrip(".,;*_")
            if SOCIAL_RE.search(re.sub(r"^https?://", "", url).split("/")[0].split("?")[0].lower()):
                found.setdefault(key_of(resolved.get(url.split("?")[0], url)), url)
    posts = {**{v["id"]: (v["url"], v["status"]) for v in s.tt.values()},
             **{p["id"]: (p["url"], p["status"]) for p in s.x.values()},
             **{key_of(p["url"]): (p["url"], p["status"]) for p in s.other.values()}}
    for body in s.x_threads.values():  # a link to a later post of a saved thread is saved too
        for tweet in body.get("tweets") or []:
            posts.setdefault(tweet["id"], (tweet.get("url"), "saved in a thread"))
    groups = {}
    for key, url in found.items():
        if key not in posts:
            groups.setdefault(reason(url), []).append(url)
    failed = [(u, st) for u, st in posts.values() if st.startswith(("failed", "no comments"))]
    partial = [(u, st) for u, st in posts.values() if "left" in st or "not fetched" in st]
    lines = ["# Not scraped", "", f"## Tried, nothing saved ({len(failed)})", ""]
    lines += [f"- {u}: {st}" for u, st in failed] or ["(none)"]
    lines += ["", f"## Saved in part ({len(partial)})", ""] + ([f"- {u}: {st}" for u, st in partial] or ["(none)"])
    for title, urls in sorted(groups.items()):
        lines += ["", f"## {title} ({len(urls)})", ""] + [f"- {u}" for u in sorted(urls, key=str.lower)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(found), sum(key in posts for key in found), sum(map(len, groups.values()))


def write_log(started, args, outputs, counts, lists):
    finished = datetime.now()
    path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}.txt")
    suffix = 1
    while path.exists():
        suffix += 1
        path = Path(f"results-log-{started:%Y-%m-%d_%H%M%S}-{suffix}.txt")
    lines = [f"Run started : {started:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {finished:%Y-%m-%d %H:%M:%S} ({(finished - started).total_seconds():.1f}s)",
             f"Input       : {args.exports}", *(f"Output      : {o}" for o in outputs), "", "SUMMARY", "-------"]
    lines += [f"{name:<32}: {value}" for name, value in counts]
    for title, items in lists:
        lines += ["", f"{title} ({len(items)})"]
        lines += [f"  {a}\n      {b}" for a, b in items] or ["  (none)"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("exports", type=Path, help="folder of batch export .json files")
    parser.add_argument("--out", type=Path, required=True, help="output folder")
    parser.add_argument("--notes", type=Path, nargs="*", default=[], help="files the links came from")
    parser.add_argument("--resolved", type=Path, help="short link, status and final URL, one per line")
    args = parser.parse_args()
    started, store, warnings = datetime.now(), Store(), []
    args.out.mkdir(parents=True, exist_ok=True)

    resolved, links = {}, {}
    if args.resolved:
        for line in args.resolved.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0].startswith("http"):
                resolved[parts[0]] = parts[2]
                links.setdefault(key_of(parts[2]), []).append(parts[0])

    done, errors, skipped, credits = load(args.exports, store)
    tt, x, other = tiktok_rows(store, links), x_rows(store), other_rows(store)
    outputs = [args.out / n for n in ("tiktok.xlsx", "x.xlsx", "instagram-reddit-youtube-pinterest.xlsx", "index.md")]
    workbook(outputs[0], [("Posts", TT_VIDEO, tt[0]), ("Comments", TT_COMMENT, tt[1]), ("Replies", TT_REPLY, tt[2])], warnings)
    workbook(outputs[1], [("Posts", X_POST, x[0]), ("Replies", X_REPLY, x[1]), ("Threads", X_THREAD, x[2])], warnings)
    workbook(outputs[2], [("Posts", O_POST, other[0]), ("Comments", O_COMMENT, other[1])], warnings)
    write_index(outputs[3], tt, x, other)
    counts = [("Total requests in exports", len(done) + len(errors) + len(skipped)), ("Done this run", len(done)),
              ("Already done (skipped)", 0), ("Skipped on purpose", len(skipped)), ("Errors", len(errors)),
              ("Credits billed in exports", credits),
              ("TikTok posts", len(tt[0])), ("TikTok comments", len(tt[1])), ("TikTok replies", len(tt[2])),
              ("X posts", len(x[0])), ("X replies", len(x[1])), ("X thread posts", len(x[2])),
              ("Other posts", len(other[0])), ("Other comments", len(other[1]))]
    if args.notes:
        outputs.append(args.out / "not-scraped.md")
        total, fetched, missed = write_not_scraped(outputs[-1], args.notes, resolved, store)
        counts += [("Social links in notes", total), ("  requested", fetched), ("  not requested", missed)]
    log = write_log(started, args, outputs, counts, [
        ("SUCCESSFUL: READ", done), ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", []),
        ("SKIPPED ON PURPOSE: NO HANDLER FOR THE TOOL", skipped), ("ERRORS", errors), ("WARNINGS", warnings)])
    for name, value in counts:
        print(f"{name:<32}: {value}")
    print(f"Log: {log.resolve()}")


if __name__ == "__main__":
    main()
