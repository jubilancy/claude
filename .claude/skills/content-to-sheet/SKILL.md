---
name: content-to-sheet
description: Turn pasted or uploaded content (blog posts, gallery pages, link lists, saved web clippings, markdown files, zips of them) into rows in a Google Sheet. Use when the user sends content and asks for it in a spreadsheet, a CSV in a sheet, or says "continue" or "new" with more files after such a task.
---

# Content to Google Sheet

The result is a Google Sheet. Do not send CSV files in chat.

## Which sheet

- "continue" or more of the same kind of content: add to the existing sheet.
- A new kind of content or "new": make a new spreadsheet, named for the content.
- If the existing sheet may have been edited, read it before replacing anything.

## Steps

1. Save the input. Uploaded files are used as they are; unpack zips into an empty scratchpad folder. For text pasted into chat, copy it out of the session transcript so links stay exact. Never retype URLs.
2. Profile every file first: entry layout, count of images or links, lines that fit no layout.
3. Parse with a script. Check `scripts/` for one that already reads the layout (`scripts/blogger/`, `scripts/tumblr/`) before writing a new one. New scripts follow the repo's CLAUDE.md (docstring, results log, README rebuild).
4. One row per item. Keep titles and names as written. Include the source link for each row.
5. Include the frontmatter and description at the top of each source file in a `source info` tab (file, field, value), using `scripts/tumblr/source_headers_to_csv.py`. Check its rows against the top of each file.
6. Everything not used goes to a `left out` tab with the reason or file name.
7. Verify before uploading:
   - every image or link in the source is in the rows or in `left out` (count them);
   - every image link answers; report or fix dead ones, and say which rows changed;
   - spot-check a few rows against the source, and look at images when you swap a link.
8. Upload, then check the last row and the tab names in the sheet.

## Uploading

- `mcp__Google_Drive__create_file` with `contentMimeType: text/csv` and `base64Content: sha256:<hex>:<absolute path>` makes a sheet without typing the data.
- For extra tabs or replacing a tab: create a temporary sheet the same way, copy its tab with `copy_sheet_to_another_spreadsheet`, rename it, freeze row 1, then trash only the temporary file you made.

## Limits

- Do not get around bot checks, logins or rate limits to fill columns. Leave them empty and say why.
- Never put cookies, `.env` files or other credentials in a sheet or the repo.
- Do not guess missing fields. Leave them blank.

## Reply

Short: the sheet link, row count, what is missing or was changed, and one line on any new script.
