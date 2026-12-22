#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "numpy", "scipy", "rembg", "onnxruntime"]
# ///
"""
cutouts.py - transparent PNG cutouts for the images in a Flickr metadata CSV or a folder

Runs on an ordinary CPU. The default method, ml-birefnet, downloads its model
(about 1 GB) on first use. A PNG that already exists is skipped. A CSV input
uses its large_url and photo_id columns. Every run writes
results-log-{timestamp}.txt in the current folder.

Usage:
    uv run scripts/images/cutouts.py photos.csv                 # writes ./cutouts/
    uv run scripts/images/cutouts.py photos.csv --limit 5       # try a few first
    uv run scripts/images/cutouts.py folder -o out --method flood
"""

import argparse
import csv
import sys
import tempfile
import time
import urllib.request as ur
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cut import ML_MODELS, cut, save_png  # noqa: E402


def sources(path: Path) -> list:
    """(name, URL or file) pairs."""
    if path.is_dir():
        return [(p.stem, p) for p in sorted(path.iterdir())
                if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".tif", ".tiff")]
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [(r["photo_id"], r["large_url"]) for r in csv.DictReader(f) if r.get("large_url")]


def make(source, out: Path, method: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        if isinstance(source, str):
            local = Path(tmp) / "source.jpg"
            request = ur.Request(source, headers={"User-Agent": "cutouts/1.0"})
            with ur.urlopen(request, timeout=60) as r:
                local.write_bytes(r.read())
            time.sleep(1)
            source = local
        rgba, _ = cut(source, method)
        save_png(rgba, out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("input", type=Path)
    ap.add_argument("-o", "--outdir", type=Path, default=Path("cutouts"))
    ap.add_argument("--method", default="ml-birefnet", choices=["threshold", "flood", *ML_MODELS])
    ap.add_argument("--limit", type=int, help="only the first N images")
    a = ap.parse_args()

    start = datetime.now()
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    written, skipped, errors, items = [], [], [], []
    try:
        items = sources(a.input)[: a.limit]
        a.outdir.mkdir(parents=True, exist_ok=True)
        if not items:
            errors.append((str(a.input), "no images found"))
    except (OSError, KeyError, UnicodeError) as e:
        errors.append((str(a.input), f"{type(e).__name__}: {e}"))

    for i, (name, source) in enumerate(items, 1):
        out = a.outdir / f"{name}.png"
        print(f"[{i}/{len(items)}] {name}", flush=True)
        if out.exists():
            skipped.append((str(source), str(out)))
            continue
        try:
            make(source, out, a.method)
            written.append((str(source), str(out)))
        except Exception as e:
            errors.append((str(source), f"{type(e).__name__}: {e}"))

    end = datetime.now()
    lines = [
        "cutouts results log",
        f"Run started : {start:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {end:%Y-%m-%d %H:%M:%S} ({(end - start).total_seconds():.0f}s)",
        f"Input       : {a.input.resolve()}",
        f"Output      : {a.outdir.resolve()}",
        "",
        "SUMMARY",
        f"  total: {len(items)}",
        f"  done this run: {len(written)}",
        f"  already done (skipped): {len(skipped)}",
        "  skipped on purpose: 0",
        f"  errors: {len(errors)}",
    ]
    for title, rows in (("SUCCESSFUL: WRITTEN", written),
                        ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", skipped), ("ERRORS", errors)):
        lines += ["", f"{title} ({len(rows)})"]
        for source, detail in rows:
            lines += [f"  {source}", f"      {detail}"]
        if not rows:
            lines.append("  (none)")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(written)} written, {len(skipped)} skipped, {len(errors)} errors. Log: {log.resolve()}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
