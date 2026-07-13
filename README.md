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

## Run the tests
```bash
python -m unittest test_crawler.py -v
```
53 tests, no network calls (all HTTP responses are mocked), covering:
extraction accuracy, link normalization, duplicate-URL detection, error
handling (404/500/timeouts/connection drops), robots.txt adherence, rate
limiting, and sitemap XML parsing.

## Architecture
`Crawler` is split into four groups of methods so each concern is testable
in isolation:
- **Pure helpers** (`normalize_link`, `_same_domain`) — no I/O.
- **Extraction methods** (`_extract_title`, `_extract_h1`, etc.) — each
  reads exactly one thing off a parsed page and can be tested with raw HTML,
  no network or mocking required.
- **robots.txt handling** (`_fetch_robots`, `is_allowed`) — loaded
  asynchronously so it never blocks the event loop (see note below).
- **Orchestration** (`crawl`, `check_sitemap`, `_process_page`) — ties the
  above together; this is the only layer that touches live HTTP responses.

Two things worth knowing if you're asked about this:
- **Rate limiting was added.** The original version only capped *concurrent*
  requests (via a semaphore) but never paused between them. `Crawler` now
  takes a `delay` parameter (seconds) applied after each request completes,
  before its concurrency slot is released — `main.py` uses `delay=0.1`.
- **A real robots.txt matching bug was caught by the test suite.** Python's
  `RobotFileParser` truncates whatever user-agent string you hand it at the
  first `/` before comparing it to `robots.txt` rules. The crawler was
  checking permissions using its full, versioned `User-Agent` header string,
  which meant a site owner writing a rule for this bot by name would
  silently never match — the crawler would fall through to the wildcard
  rule and crawl paths it should have skipped. Fixed by using a bare
  `ROBOTS_TOKEN` for `robots.txt` matching, separate from the descriptive
  `User-Agent` string sent in HTTP headers.

## Easy extensions (if you have time to go further)
- Persist audits to SQLite so you can compare runs over time (rank tracking)
- Add a `/api/audit` JSON endpoint alongside the HTML one
- Add a CSV export button on the results page
- Track basic keyword density per page for on-page SEO scoring