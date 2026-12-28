#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
new_products.py - Build sheet rows for Inspiraggio products not yet listed.

Reads saved products.json pages (p1.json, p2.json, ...) and the known handles
(a Google Sheets get_values JSON for column E), then writes the new rows,
newest first, as JSON. Makes no network requests and changes no sheet.
Writes results-log-{timestamp}.txt in the current folder on every run.

Usage:
    uv run scripts/inspiraggio/new_products.py --known handles.json --pages dl --out rows.json
"""

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

SKIP_IMAGE = re.compile(
    r"^(art[-_ ]?print|detail|decorated|front|smartist|mockup|layer|comfy|feature_wall|stylish|"
    r"art_gallery|clean-and-simple|detalles?_|copy)|-v5c|^\d+_[0-9a-f-]{20,}\.", re.I)


def artwork(p):
    if p["product_type"] != "Canvas":
        return "", "n/a (no flat artwork image)"
    images = sorted(p["images"], key=lambda i: i.get("position", 0))
    ok = lambda i: not SKIP_IMAGE.search(i["src"].split("?")[0].rsplit("/", 1)[-1])
    if len(images) > 1 and ok(images[1]):
        return images[1]["src"], "high"
    for i in images:
        if ok(i):
            return i["src"], "medium"
    return "", "none"


def row(p, now):
    tags = p["tags"] if isinstance(p["tags"], str) else ", ".join(p["tags"])
    prices = [v["price"] for v in p["variants"]]
    return [now, "new", p["title"], f"https://www.inspiraggio.com/products/{p['handle']}",
            p["handle"], p["created_at"][:10], p["product_type"],
            min(prices, key=float) if prices else "", *artwork(p), tags]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--known", required=True)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    start = datetime.now()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    rows, known_items, errors, products = [], [], [], {}
    try:
        data = json.loads(Path(a.known).read_text())
        known = {r[0] for r in data.get("values", []) if r}
        for f in sorted(Path(a.pages).glob("p*.json")):
            try:
                for p in json.loads(f.read_text())["products"]:
                    products[p["handle"]] = p
            except Exception as e:
                errors.append((str(f), repr(e)))
        for h, p in products.items():
            if h in known:
                known_items.append((h, "already in sheet"))
                continue
            try:
                rows.append(row(p, now))
            except Exception as e:
                errors.append((h, repr(e)))
    except Exception as e:
        errors.append((a.known, repr(e)))
    rows.sort(key=lambda r: r[5], reverse=True)
    Path(a.out).write_text(json.dumps(rows, ensure_ascii=False))

    end = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    n = 1
    while log.exists():
        n += 1
        log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}-{n}.txt")
    lines = [f"Run started : {start:%Y-%m-%d %H:%M:%S}",
             f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).total_seconds():.1f}s)",
             f"Input       : {a.pages} (known handles: {a.known})", f"Output      : {a.out}", "",
             "SUMMARY", f"  total: {len(products)}", f"  done this run: {len(rows)}",
             f"  already done (skipped): {len(known_items)}", "  skipped on purpose: 0",
             f"  errors: {len(errors)}"]
    for title, items in (("SUCCESSFUL: WRITTEN", [(r[4], r[2]) for r in rows]),
                         ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", known_items),
                         ("ERRORS", errors), ("WARNINGS", [])):
        lines += ["", f"{title} ({len(items)})"]
        lines += [f"{i}\n    {d}" for i, d in items] or ["(none)"]
    log.write_text("\n".join(lines) + "\n")
    print(f"{len(rows)} new, {len(errors)} errors. Log: {log.resolve()}")


if __name__ == "__main__":
    main()
