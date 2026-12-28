# Cute Cloudflare Pages template

A one-page link card with a custom 404 and dark mode. No build step.

## Deploy

1. In the Cloudflare dashboard, open **Workers & Pages** and select **Create application**.
2. Continue to Pages, then **Import an existing Git repository**.
3. Pick this repository and set:
   - **Build command:** leave blank
   - **Root directory (advanced):** `cloudflare-pages-template`
4. **Save and Deploy**.

## Make it yours

- Words and links: `index.html`
- Colours: the variables at the top of `style.css`
- Response headers: `_headers`

## Docs

- [Git integration](https://developers.cloudflare.com/pages/get-started/git-integration/) (Cloudflare now points new Git-connected apps to Workers Builds)
- [Custom 404 pages](https://developers.cloudflare.com/pages/configuration/serving-pages/)
- [Headers](https://developers.cloudflare.com/pages/configuration/headers/)
