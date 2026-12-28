#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["ijson"]
# ///
"""
convert_data.py - convert every JSON/XML/CSV file in a folder to one target format, streaming so large files work.

What it does:
- Run it in a folder with the target format: every .json, .xml and .csv file in
  that folder (not subfolders) is converted to it. Files already in the target
  format are left alone.
- Streams record by record, so memory use stays small whatever the file size.
  JSON is read with ijson (a top-level array, or the first array of objects
  inside a top-level object, is streamed); XML is read with iterparse; CSV row
  by row. Output is written to a .tmp file and renamed when finished, so an
  interrupted run never leaves a half-written file that looks complete.
- JSON <-> CSV: a list of objects becomes rows. Nested objects are flattened to
  dotted column names (a.b); lists inside a row are written as JSON text. When
  writing CSV the input is read twice (once to collect all column names, once to
  write), so columns missing from the first rows are never lost.
- XML <-> JSON: the root's direct children are the records. Attributes become
  "@name" keys, element text "#text", repeated children a list. Writing XML uses
  <rows><row> (or the root/record names the XML input had).
- CSV values are strings. A JSON file that is one object with no array of objects
  inside is treated as a single record.
- Skips an output file that already exists (use --force to overwrite), and a
  second input that would write to the same output name as an earlier one.
- Writes results-log-{timestamp}.txt in the current folder every run, with lists
  of written (with record counts), already-done, skipped-on-purpose, errors and
  warnings. A failure on one file never stops the run.

Usage:
    uv run convert_data.py json              # every .xml/.csv in this folder -> .json
    uv run convert_data.py csv               # every .json/.xml in this folder -> .csv
    uv run convert_data.py xml --dir data    # convert the files in ./data instead
    uv run convert_data.py json --outdir out # write into ./out
    uv run convert_data.py json --force      # overwrite existing outputs
"""

import argparse
import csv
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import ijson

FORMATS = ("json", "xml", "csv")
PROGRESS_EVERY = 100_000


# ---------- helpers ----------

def _json_default(o):
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    raise TypeError(f"not JSON serializable: {type(o).__name__}")


def _flatten(obj, prefix=""):
    flat = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            flat.update(_flatten(v, f"{prefix}{k}."))
        if not obj:
            flat[prefix[:-1]] = ""
    elif isinstance(obj, list):
        flat[prefix[:-1]] = json.dumps(obj, ensure_ascii=False, default=_json_default)
    else:
        flat[prefix[:-1]] = "" if obj is None else obj
    return flat


def _name(key) -> str:
    n = re.sub(r"[^\w.\-]", "_", str(key))
    return n if re.match(r"[A-Za-z_]", n) else f"_{n}"


def progress(gen, label):
    n = 0
    for item in gen:
        n += 1
        if n % PROGRESS_EVERY == 0:
            print(f"    {label}: {n:,} records...", flush=True)
        yield item


# ---------- readers (each returns a fresh iterator of records) ----------

def _elem_to_data(el):
    children = list(el)
    if not children and not el.attrib:
        return (el.text or "").strip()
    out = {f"@{k}": v for k, v in el.attrib.items()}
    for ch in children:
        val = _elem_to_data(ch)
        if ch.tag in out:
            if not isinstance(out[ch.tag], list):
                out[ch.tag] = [out[ch.tag]]
            out[ch.tag].append(val)
        else:
            out[ch.tag] = val
    text = (el.text or "").strip()
    if text:
        out["#text"] = text
    return out


def read_csv(path, meta):
    with open(path, newline="", encoding="utf-8-sig") as f:
        yield from csv.DictReader(f)


def read_xml(path, meta):
    depth, root, any_child = 0, None, False
    for ev, el in ET.iterparse(path, events=("start", "end")):
        if ev == "start":
            depth += 1
            if depth == 1:
                root = el
                meta["root"] = el.tag
        else:
            if depth == 2:
                any_child = True
                meta.setdefault("tag", el.tag)
                meta.setdefault("tags", set()).add(el.tag)
                yield _elem_to_data(el)
                root.clear()
            elif depth == 1 and not any_child:
                yield _elem_to_data(el)  # root with no children: one record
            depth -= 1


def _first_nonspace(path):
    with open(path, "rb") as f:
        while True:
            chunk = f.read(8192)
            if not chunk:
                return b""
            s = chunk.lstrip(b"\xef\xbb\xbf \t\r\n")
            if s:
                return s[:1]


def _find_record_prefix(path):
    """Prefix of the first array of objects inside a top-level JSON object."""
    with open(path, "rb") as f:
        prev = None
        for prefix, event, _ in ijson.parse(f):
            if prev and prev[1] == "start_array" and event == "start_map":
                return prev[0] + ".item"
            prev = (prefix, event)
    return None


def read_json(path, meta):
    first = _first_nonspace(path)
    if first == b"[":
        prefix = "item"
    elif first == b"{":
        prefix = _find_record_prefix(path)
    else:
        raise ValueError("not a JSON array or object")
    if prefix is None:
        with open(path, encoding="utf-8-sig") as f:
            yield json.load(f)
        return
    with open(path, "rb") as f:
        yield from ijson.items(f, prefix)


READERS = {"json": read_json, "xml": read_xml, "csv": read_csv}


# ---------- writers (take a record-iterator factory, return record count) ----------

def write_json(make_records, meta, out):
    n = 0
    out.write("[")
    for rec in make_records():
        out.write(",\n" if n else "\n")
        text = json.dumps(rec, ensure_ascii=False, indent=2, default=_json_default)
        out.write("  " + text.replace("\n", "\n  "))
        n += 1
    out.write("\n]\n" if n else "]\n")
    return n


def write_csv(make_records, meta, out):
    cols, seen = [], set()
    for rec in make_records():  # pass 1: collect every column name
        row = _flatten(rec) if isinstance(rec, dict) else {"value": rec}
        for k in row:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    w = csv.DictWriter(out, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    n = 0
    for rec in make_records():  # pass 2: write
        w.writerow(_flatten(rec) if isinstance(rec, dict) else {"value": rec})
        n += 1
    return n


def _build(parent, key, value):
    if isinstance(value, list):
        for item in value:
            _build(parent, key, item)
        return
    el = ET.SubElement(parent, _name(key))
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "#text":
                el.text = str(v)
            elif str(k).startswith("@"):
                el.set(_name(str(k)[1:]), str(v))
            else:
                _build(el, k, v)
    elif value is not None:
        el.text = str(value)


def write_xml(make_records, meta, out):
    root_tag = _name(meta.get("root", "rows"))
    rec_tag = meta.get("tag", "row")
    out.write(f"<?xml version='1.0' encoding='utf-8'?>\n<{root_tag}>\n")
    n = 0
    for rec in make_records():
        holder = ET.Element("h")
        _build(holder, rec_tag, rec)
        for el in holder:
            ET.indent(el, space="  ", level=1)
            out.write("  " + ET.tostring(el, encoding="unicode") + "\n")
        n += 1
    out.write(f"</{root_tag}>\n")
    return n


WRITERS = {"json": write_json, "csv": write_csv, "xml": write_xml}


def convert_file(src: Path, src_fmt: str, dest: Path, to: str):
    """Returns (record_count, warnings). Writes via a .tmp file, renamed on success."""
    meta = {}
    label = src.name

    def make_records():
        return progress(READERS[src_fmt](src, meta), label)

    tmp = dest.with_name(dest.name + ".tmp")
    warns = []
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as out:
            n = WRITERS[to](make_records, meta, out)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()
    if len(meta.get("tags", ())) > 1:
        warns.append(f"XML root has differently named children {sorted(meta['tags'])}; all were written as records")
    if n == 0:
        warns.append("no records found")
    return n, warns


# ---------- log ----------

def write_log(path, started, finished, indir, outdir, total, written, already, skipped, errors, warnings):
    def block(title, items):
        lines = [f"{title} ({len(items)})"]
        if not items:
            lines.append("  (none)")
        for item, detail in items:
            lines.append(f"  {item}")
            if detail:
                lines.append(f"      {detail}")
        return lines + [""]

    fmt = "%Y-%m-%d %H:%M:%S"
    lines = [
        f"Run started : {started.strftime(fmt)}",
        f"Run finished: {finished.strftime(fmt)} (duration {str(finished - started).split('.')[0]})",
        f"Input       : {indir}",
        f"Output      : {outdir}",
        "",
        "SUMMARY",
        f"  Total files found      : {total}",
        f"  Done this run          : {len(written)}",
        f"  Already done (skipped) : {len(already)}",
        f"  Skipped on purpose     : {len(skipped)}",
        f"  Errors                 : {len(errors)}",
        "",
    ]
    for title, items in [
        ("SUCCESSFUL: WRITTEN", written),
        ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already),
        ("SKIPPED ON PURPOSE: ALREADY TARGET FORMAT OR NAME CLASH", skipped),
        ("ERRORS", errors),
        ("WARNINGS", warnings),
    ]:
        lines += block(title, items)
    Path(path).write_text("\n".join(lines), encoding="utf-8")


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description="Convert every JSON/XML/CSV file in a folder to one format.")
    ap.add_argument("to", choices=FORMATS, help="target format")
    ap.add_argument("--dir", default=".", help="folder to convert (default: current folder)")
    ap.add_argument("--outdir", help="write outputs here (default: next to each input)")
    ap.add_argument("--force", action="store_true", help="overwrite existing output files")
    args = ap.parse_args()

    started = datetime.now()
    log_path = f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt"
    indir = Path(args.dir)
    outdir = Path(args.outdir) if args.outdir else None
    if outdir:
        outdir.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in indir.iterdir() if p.is_file() and p.suffix.lower().lstrip(".") in FORMATS)
    written, already, skipped, errors, warnings = [], [], [], [], []
    claimed = {}

    for src in files:
        src_fmt = src.suffix.lower().lstrip(".")
        if src_fmt == args.to:
            skipped.append((src.name, "already in the target format"))
            continue
        dest = (outdir or src.parent) / f"{src.stem}.{args.to}"
        if dest in claimed:
            skipped.append((src.name, f"would write {dest.name}, already written from {claimed[dest]}"))
            continue
        claimed[dest] = src.name
        if dest.exists() and not args.force:
            already.append((src.name, str(dest)))
            continue
        t0 = time.time()
        print(f"{src.name} -> {dest}", flush=True)
        try:
            n, warns = convert_file(src, src_fmt, dest, args.to)
            written.append((src.name, f"{dest}  ({n:,} records, {time.time() - t0:.1f}s)"))
            warnings += [(src.name, w) for w in warns]
        except Exception as e:  # one failure never stops the run
            errors.append((src.name, f"{type(e).__name__}: {e}"))
            print(f"  FAILED: {e}", file=sys.stderr)

    write_log(log_path, started, datetime.now(), indir, outdir or "(next to each input)",
              len(files), written, already, skipped, errors, warnings)
    print(f"Done. {len(written)} written, {len(already)} already done, "
          f"{len(skipped)} skipped, {len(errors)} errors.\nResults log: {log_path}")


if __name__ == "__main__":
    main()
