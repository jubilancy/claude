#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# ///
"""
quotes_unpivot.py - Wide quotes CSV (quote/N/type, langcode, language, text ...) -> long CSV, one quote per row.

What it does:
- Reads a wide CSV whose columns come in groups of four per quote
  (quote/0/type, quote/0/langcode, quote/0/language, quote/0/text, quote/1/...).
- Writes a CSV with just four columns: quote/0/type, quote/0/langcode,
  quote/0/language, quote/0/text. Each quote group becomes its own row.
- Groups that are completely empty are skipped on purpose.
- Optional --keep-workcode adds the _workcode column as a first column, so each
  quote can be traced back to its work.
- Writes results-log-{timestamp}.txt in the current folder every run.

Usage:
    uv run scripts/convert/quotes_unpivot.py worktoquotes_small.csv
    uv run scripts/convert/quotes_unpivot.py in.csv --output quotes.csv
    uv run scripts/convert/quotes_unpivot.py in.csv --keep-workcode
"""

import argparse
import csv
import re
import sys
from datetime import datetime
from pathlib import Path

FIELDS = ["type", "langcode", "language", "text"]
OUT_COLUMNS = [f"quote/0/{f}" for f in FIELDS]
GROUP_RE = re.compile(r"^quote/(\d+)/(type|langcode|language|text)$")


def write_log(path, start, inp, out, total, written, empty, errors, warnings):
    end = datetime.now()

    def block(title, items):
        lines = [f"{title} ({len(items)})"]
        if not items:
            lines.append("  (none)")
        for a, b in items:
            lines.append(f"  {a}")
            lines.append(f"      {b}")
        return "\n".join(lines)

    text = "\n".join([
        f"Run started : {start:%Y-%m-%d %H:%M:%S}",
        f"Run finished: {end:%Y-%m-%d %H:%M:%S} (duration {end - start})",
        f"Input       : {inp}",
        f"Output      : {out}",
        "",
        "SUMMARY",
        f"  Total quote groups checked      : {total}",
        f"  Done this run (rows written)    : {len(written)}",
        f"  Already done (skipped)          : 0",
        f"  Skipped on purpose (empty)      : {len(empty)}",
        f"  Errors                          : {len(errors)}",
        "",
        block("SUCCESSFUL: WRITTEN", written),
        "",
        "SUCCESSFUL: SKIPPED, ALREADY IN OUTPUT (0)\n  (none)",
        "",
        block("SKIPPED ON PURPOSE: EMPTY QUOTE GROUP", empty),
        "",
        block("ERRORS", errors),
        "",
        block("WARNINGS", warnings),
        "",
    ])
    path.write_text(text, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--output", help="default: <input>-quotes.csv")
    ap.add_argument("--keep-workcode", action="store_true", help="add _workcode as first column")
    a = ap.parse_args()

    start = datetime.now()
    inp = Path(a.input)
    out = Path(a.output) if a.output else inp.with_name(inp.stem + "-quotes.csv")
    log = Path(f"results-log-{start:%Y-%m-%d_%H%M%S}.txt")
    written, empty, errors, warnings = [], [], [], []
    total = 0

    try:
        with inp.open(encoding="utf-8-sig", newline="") as f:
            rdr = csv.reader(f)
            header = next(rdr)
            groups = {}
            for i, name in enumerate(header):
                m = GROUP_RE.match(name)
                if m:
                    groups.setdefault(int(m.group(1)), {})[m.group(2)] = i
            wc = header.index("_workcode") if "_workcode" in header else None
            if a.keep_workcode and wc is None:
                warnings.append(("_workcode", "column not found; written without it"))
            cols = (["_workcode"] if a.keep_workcode and wc is not None else []) + OUT_COLUMNS
            with out.open("w", encoding="utf-8", newline="") as fo:
                w = csv.writer(fo, quoting=csv.QUOTE_MINIMAL)
                w.writerow(cols)
                for rown, row in enumerate(rdr, start=2):
                    code = row[wc] if wc is not None and wc < len(row) else ""
                    for n in sorted(groups):
                        total += 1
                        g = groups[n]
                        vals = [row[g[k]] if k in g and g[k] < len(row) else "" for k in FIELDS]
                        label = f"row {rown}, quote/{n} (_workcode {code})"
                        try:
                            if not any(v.strip() for v in vals):
                                empty.append((label, "all four fields empty"))
                                continue
                            w.writerow(([code] if a.keep_workcode and wc is not None else []) + vals)
                            written.append((label, vals[3][:80]))
                        except Exception as e:  # one bad item never stops the run
                            errors.append((label, repr(e)))
    except Exception as e:
        errors.append((str(inp), repr(e)))

    write_log(log, start, inp, out, total, written, empty, errors, warnings)
    print(f"Wrote {len(written)} rows to {out}; log: {log}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
