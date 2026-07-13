import asyncio

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from audit import audit_page, find_duplicates
from crawler import Crawler

app = FastAPI(title="Simple SEO Audit Tool")
templates = Jinja2Templates(directory="templates")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.post("/audit", response_class=HTMLResponse)
async def run_audit(request: Request, url: str = Form(...), max_pages: int = Form(20)):
    if not url.startswith("http"):
        url = "https://" + url

    crawler = Crawler(start_url=url, max_pages=max_pages, delay=0.1)
    pages, sitemap = await asyncio.gather(crawler.crawl(), crawler.check_sitemap())

    for page in pages:
        page["issues"] = audit_page(page)

    duplicates = find_duplicates(pages)

    summary = {
        "pages_crawled": len(pages),
        "pages_with_issues": sum(1 for p in pages if p["issues"]),
        "total_issues": sum(len(p["issues"]) for p in pages),
        "duplicate_titles": len(duplicates["duplicate_titles"]),
        "duplicate_meta_descriptions": len(duplicates["duplicate_meta_descriptions"]),
        "duplicate_content": len(duplicates["duplicate_content"]),
        "sitemap_broken_urls": len(sitemap["broken_urls"]),
    }

    return templates.TemplateResponse(
        request,
        "results.html",
        {
            "start_url": url,
            "pages": pages,
            "summary": summary,
            "duplicates": duplicates,
            "sitemap": sitemap,
        },
    )
