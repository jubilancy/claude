#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
convert_data.py - convert files between JSON, XML and CSV (any direction).

What it does:
- Takes one or more input files (.json, .xml, .csv) and writes each one as the
  target format, next to the input or into --outdir. No dependencies (standard library only).
- JSON <-> CSV: a list of objects becomes rows. Nested objects are flattened to
  dotted column names (a.b); lists inside a row are written as JSON text.
  CSV values come back as strings.
- XML <-> JSON: attributes become "@name" keys, element text becomes "#text",
  repeated child elements become a list.
- CSV/JSON -> XML: a list of rows is written as <rows><row>...</row></rows>.
  Names that are not valid XML names are cleaned up (spaces -> _).
- XML -> CSV: the first repeated element (list of records) becomes the rows.
- Skips an output file that already exists (use --force to overwrite).
- Writes results-log-{timestamp}.txt in the current folder every run, with
  lists of written, already-done, skipped-on-purpose, errors and warnings.

Usage:
    uv run scripts/convert/convert_data.py data.json --to csv
    uv run scripts/convert/convert_data.py data.xml --to json
    uv run scripts/convert/convert_data.py *.csv --to xml --outdir converted
    uv run scripts/convert/convert_data.py data.json --to xml --force
"""

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

FORMATS = ("json", "xml", "csv")


# ---------- readers ----------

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


def read_data(path: Path, fmt: str):
    if fmt == "json":
        return json.loads(path.read_text(encoding="utf-8-sig"))
    if fmt == "csv":
        with path.open(newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    root = ET.parse(path).getroot()
    return {root.tag: _elem_to_data(root)}


# ---------- writers ----------

def _flatten(obj, prefix=""):
    flat = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            flat.update(_flatten(v, f"{prefix}{k}."))
    elif isinstance(obj, list):
        flat[prefix[:-1]] = json.dumps(obj, ensure_ascii=False)
    else:
        flat[prefix[:-1]] = "" if obj is None else obj
    return flat


def _records(data):
    """The list of records to turn into CSV rows."""
    if isinstance(data, list):
        return data
    queue = [data]
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, dict):
            for v in cur.values():
                if isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
                    return v
                queue.append(v)
    return [data]


def write_csv(data, path: Path):
    rows = [_flatten(r) if isinstance(r, dict) else {"value": r} for r in _records(data)]
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def write_json(data, path: Path):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _name(key) -> str:
    n = re.sub(r"[^\w.\-]", "_", str(key))
    return n if re.match(r"[A-Za-z_]", n) else f"_{n}"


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


def write_xml(data, path: Path):
    if isinstance(data, dict) and len(data) == 1 and not isinstance(next(iter(data.values())), list):
        data = dict(data)
    elif isinstance(data, list):
        data = {"rows": {"row": data}}
    else:
        data = {"root": data}
    key, value = next(iter(data.items()))
    holder = ET.Element("holder")
    _build(holder, key, value)
    root = holder[0]
    ET.indent(root) if hasattr(ET, "indent") else None
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


WRITERS = {"json": write_json, "csv": write_csv, "xml": write_xml}


# ---------- log ----------

def write_log(path, started, finished, inputs, outdir, written, already, skipped, errors, warnings):
    def block(title, items):
        out = [f"{title} ({len(items)})"]
        out += ["  (none)"] if not items else [x for i, d in items for x in (f"  {i}", f"      {d}" if d else None) if x]
        return out + [""]

    fmt = "%Y-%m-%d %H:%M:%S"
    lines = [
        f"Run started : {started.strftime(fmt)}",
        f"Run finished: {finished.strftime(fmt)} (duration {str(finished - started).split('.')[0]})",
        f"Input       : {', '.join(inputs)}",
        f"Output      : {outdir or '(next to each input)'}",
        "",
        "SUMMARY",
        f"  Total inputs           : {len(inputs)}",
        f"  Done this run          : {len(written)}",
        f"  Already done (skipped) : {len(already)}",
        f"  Skipped on purpose     : {len(skipped)}",
        f"  Errors                 : {len(errors)}",
        "",
    ]
    for title, items in [
        ("SUCCESSFUL: WRITTEN", written),
        ("SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT", already),
        ("SKIPPED ON PURPOSE: SAME FORMAT OR UNKNOWN TYPE", skipped),
        ("ERRORS", errors),
        ("WARNINGS", warnings),
    ]:
        lines += block(title, items)
    Path(path).write_text("\n".join(lines), encoding="utf-8")


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description="Convert between JSON, XML and CSV.")
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--to", required=True, choices=FORMATS)
    ap.add_argument("--outdir")
    ap.add_argument("--force", action="store_true", help="overwrite existing output files")
    args = ap.parse_args()

    started = datetime.now()
    log_path = f"results-log-{started.strftime('%Y-%m-%d_%H%M%S')}.txt"
    written, already, skipped, errors, warnings = [], [], [], [], []
    if args.outdir:
        Path(args.outdir).mkdir(parents=True, exist_ok=True)

    for name in args.inputs:
        src = Path(name)
        src_fmt = src.suffix.lower().lstrip(".")
        if src_fmt not in FORMATS:
            skipped.append((name, f"unknown file type '.{src_fmt}'"))
            continue
        if src_fmt == args.to:
            skipped.append((name, "already in the target format"))
            continue
        dest = Path(args.outdir or src.parent) / f"{src.stem}.{args.to}"
        if dest.exists() and not args.force:
            already.append((name, str(dest)))
            continue
        try:
            data = read_data(src, src_fmt)
            if args.to == "csv" and not isinstance(data, (list, dict)):
                raise ValueError("nothing tabular to write")
            WRITERS[args.to](data, dest)
            written.append((name, str(dest)))
            print(f"{name} -> {dest}")
        except Exception as e:  # one failure never stops the run
            errors.append((name, f"{type(e).__name__}: {e}"))
            print(f"FAILED {name}: {e}", file=sys.stderr)

    write_log(log_path, started, datetime.now(), args.inputs, args.outdir,
              written, already, skipped, errors, warnings)
    print(f"Done. {len(written)} written, {len(already)} already done, "
          f"{len(skipped)} skipped, {len(errors)} errors.\nResults log: {log_path}")


if __name__ == "__main__":
    main()
