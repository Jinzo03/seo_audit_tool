import json


def audit_page(page: dict) -> list:
    """Run the technical SEO checklist against a single crawled page."""
    issues = []

    if page.get("error"):
        issues.append(f"Request failed: {page['error']}")
        return issues

    status = page.get("status_code")
    if status and status >= 400:
        issues.append(f"Broken page (status {status})")
        return issues

    if not page.get("title"):
        issues.append("Missing title tag")
    else:
        length = len(page["title"])
        if length < 30 or length > 60:
            issues.append(f"Title length not ideal ({length} chars, aim for 30-60)")

    if not page.get("meta_description"):
        issues.append("Missing meta description")
    else:
        length = len(page["meta_description"])
        if length < 70 or length > 160:
            issues.append(f"Meta description length not ideal ({length} chars, aim for 70-160)")

    h1_count = page.get("h1_count", 0)
    if h1_count == 0:
        issues.append("Missing H1 tag")
    elif h1_count > 1:
        issues.append(f"Multiple H1 tags found ({h1_count})")

    if not page.get("canonical"):
        issues.append("Missing canonical tag")

    meta_robots = page.get("meta_robots") or ""
    if "noindex" in meta_robots.lower():
        issues.append("Page is set to noindex")

    if not page.get("has_viewport"):
        issues.append("Missing mobile viewport meta tag")

    missing_alt = page.get("images_missing_alt", 0)
    if missing_alt > 0:
        issues.append(f"{missing_alt} image(s) missing alt text")

    word_count = page.get("word_count", 0)
    if word_count < 300:
        issues.append(f"Thin content ({word_count} words)")

    if not page.get("is_https"):
        issues.append("Page not served over HTTPS")

    response_time = page.get("response_time_ms", 0)
    if response_time > 2000:
        issues.append(f"Slow response time ({response_time} ms)")

    for i, raw_block in enumerate(page.get("structured_data_raw", []), start=1):
        try:
            parsed = json.loads(raw_block)
        except (json.JSONDecodeError, TypeError):
            issues.append(f"Invalid structured data block #{i} (not valid JSON)")
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if isinstance(item, dict) and "@type" not in item:
                issues.append(f"Structured data block #{i} missing @type")

    return issues


def find_duplicates(pages: list) -> dict:
    """Flag titles, meta descriptions, and body content that repeat across multiple pages."""
    titles: dict = {}
    descriptions: dict = {}
    content_hashes: dict = {}

    for page in pages:
        if page.get("title"):
            titles.setdefault(page["title"], []).append(page["url"])
        if page.get("meta_description"):
            descriptions.setdefault(page["meta_description"], []).append(page["url"])
        # Only compare content on pages with enough text to make a match meaningful —
        # otherwise near-empty pages (e.g. redirects, stub pages) all "match" trivially.
        if page.get("content_hash") and page.get("word_count", 0) >= 20:
            content_hashes.setdefault(page["content_hash"], []).append(page["url"])

    return {
        "duplicate_titles": {t: urls for t, urls in titles.items() if len(urls) > 1},
        "duplicate_meta_descriptions": {d: urls for d, urls in descriptions.items() if len(urls) > 1},
        "duplicate_content": {h: urls for h, urls in content_hashes.items() if len(urls) > 1},
    }