---
title: CSS layouts
type: wikitext-split
source: a3acb633-merged_files.txt
concepts:
  - css grid
  - inline css
  - homepage layout
tags:
  - wikipedia
  - wikitext
  - css-layouts
---

# CSS layouts

Text inside the code blocks is verbatim from the source file. Each block lists where it came from; identical blocks found in several source files are written once.

Blocks: 1

## CSS grid and flex tables

**Source:** wiki-css.txt L1–34

```wikitext
{| class="wiki-userpage-grid" style="display: grid; grid-template-columns: repeat(6, 1fr); grid-template-rows: repeat(8, 1fr); gap: 8px; width: 100%; background-color: #fdf6e9; padding: 10px; border-spacing: 0;"
|-
| style="grid-column: span 6; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 1
|-
| style="grid-column: span 2; grid-row: 2; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 2
|-
| style="grid-column: span 2; grid-row: 3; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 3
|-
| style="grid-column: span 2; grid-row: 4; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 4
|-
| style="grid-column: span 2; grid-row: 5; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 5
|-
| style="grid-column: span 2; grid-row: 6; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 6
|-
| style="grid-column: span 2; grid-row: 7; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 7
|-
| style="grid-column: span 2; grid-row: 8; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 8
|-
| style="grid-column: 3 / span 2; grid-row: 2 / span 7; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center;" | 16
|-
| style="grid-column: 5 / span 2; grid-row: 2; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 9
|-
| style="grid-column: 5 / span 2; grid-row: 3; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 10
|-
| style="grid-column: 5 / span 2; grid-row: 4; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 11
|-
| style="grid-column: 5 / span 2; grid-row: 5; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 12
|-
| style="grid-column: 5 / span 2; grid-row: 6; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 13
|-
| style="grid-column: 5 / span 2; grid-row: 7; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 14
|-
| style="grid-column: 5 / span 2; grid-row: 8; background: #fff; border: 1px solid #000; border-radius: 8px; display: flex; align-items: center; justify-content: center; min-height: 50px;" | 15
|}
```
