---
name: flickr-metadata
description: Export metadata for Flickr photos and albums to CSV with gallery-dl (no API key or Flickr Pro) and save the CSVs to Google Drive. Use when the user pastes Flickr links and asks for metadata, a CSV, or all photos in an album.
---

# Flickr metadata

Script: `arena/flickr.py` (gallery-dl). Nothing is downloaded except metadata.

## Steps

1. Put the Flickr links, one per line, in a `urls.txt` in the scratchpad. Use one file and one CSV per album, named after the account and album.
2. Run from the scratchpad:

   ```bash
   uv run <repo>/arena/flickr.py fetch urls.txt <name>.csv --no-contexts
   ```

   Drop `--no-contexts` only if the user wants the albums, groups and galleries of each photo (much slower).
3. An album list URL (`/photos/NAME/albums/`) writes `<name>_albums.csv`. Ask which albums to fetch; use `--all-albums` only if the user asks for all of them.
4. Read the `results-log-*.txt`. Compare the photo count with the album's count and report any gap. On errors or HTTP 429, rerun the same command; add `--config slow.json` containing `{"extractor":{"flickr":{"sleep-request":3,"sleep-429":60,"retries":6}}}`. Finished photos are skipped.
5. Upload each CSV to the Google Drive folder "Flickr metadata CSVs" (find it by title; create it if missing). Pass `base64Content` as `sha256:<hash>:<absolute path>` so the file is not typed out, with `contentMimeType` `text/csv` and `disableConversionToGoogleType` true. If a file of the same name is already there, ask before adding another.
6. Reply with the folder link and the row counts.
