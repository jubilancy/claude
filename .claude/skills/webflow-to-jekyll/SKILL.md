---
name: webflow-to-jekyll
description: Convert a Webflow site into a Jekyll theme. Use when the user sends a Webflow export zip or a published Webflow link and wants a Jekyll theme or site, or wants to move a Webflow design to GitHub Pages.
---

# Webflow to Jekyll

The converter is `scripts/webflow/webflow_to_jekyll.py`. Its docstring lists every option.

## Steps

1. Pick the input. A code export (`.zip`) has no CMS content. If the site uses CMS lists, use the published link instead, or ask for it.
2. Run it from a scratch folder, not the repo:
   `uv run <repo>/scripts/webflow/webflow_to_jekyll.py <zip or link> --zip`
3. Read the results log. Fix or report each error and warning.
4. Build the theme with Jekyll and compare it with the original at desktop and phone width in a browser: same layout, no missing images, no failed requests, and working menus, sorting and animations. GitHub Pages uses its own Jekyll version, listed at https://pages.github.com/versions.json, so build with that one too.
5. If the converter gets something wrong, fix the script, not only the theme.
6. Save the theme zip to `/mnt/project-files/webflow/` when that folder exists, and attach it.

## Limits

- Never commit a converted theme to this repo, which is public. Fonts, images and text belong to the original site.
- Webflow forms, site search, password pages and ecommerce need Webflow's hosting. Say which ones the site uses.

## Reply

Short: the theme, what matches the original, and what will not work outside Webflow.
