# Simple SEO Audit Tool

A minimal Semrush-style tool: a crawler bot + a web interface for a technical SEO audit.

## Stack
- **FastAPI** — web app and API
- **httpx** (async) — the crawler's HTTP client
- **BeautifulSoup + lxml** — HTML parsing
- **Jinja2** — server-rendered templates (no separate frontend build needed)

## How it works
1. `crawler.py` does a breadth-first crawl of a domain, staying on the same
   domain, respecting `robots.txt`, and stopping at a page limit.
2. For each page it extracts: title, meta description, H1s, canonical tag,
   meta robots, viewport tag, image alt-text coverage, word count, HTTPS,
   response time, and internal/external link counts.
3. `audit.py` runs a technical SEO checklist against every crawled page
   (missing/oversized titles and meta descriptions, missing H1 or multiple
   H1s, missing canonical, noindex pages, missing viewport tag, images
   without alt text, thin content, non-HTTPS pages, slow responses) and
   flags duplicate titles/meta descriptions across the whole site.
4. `main.py` wires it into two routes: a form to submit a URL, and a
   results page with a summary + a per-page issues table.

## Run it
```bash
pip install -r requirements.txt
uvicorn main:app --reload
```
Then open http://127.0.0.1:8000, enter a URL, and run the audit.

## Easy extensions (if you have time to go further)
- Persist audits to SQLite so you can compare runs over time (rank tracking)
- Add a `/api/audit` JSON endpoint alongside the HTML one
- Add a CSV export button on the results page
- Track basic keyword density per page for on-page SEO scoring
