import asyncio
import hashlib
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

USER_AGENT = "SimpleSEOAuditBot/1.0 (+internship project)"  # sent in the actual HTTP request headers
ROBOTS_TOKEN = "SimpleSEOAuditBot"  # used to match robots.txt "User-agent:" rules

# NOTE: Python's RobotFileParser truncates whatever useragent string you pass to
# can_fetch() at the first "/" before comparing it to robots.txt rules (see
# Entry.applies_to in the stdlib). If we passed the full USER_AGENT string above,
# it would get truncated to "simpleseoauditbot" internally and could then never
# match a robots.txt rule written against the full string — the rule would
# silently be skipped and we'd fall through to the wildcard "*" entry instead.
# ROBOTS_TOKEN avoids that by using the bare name robots.txt authors would
# actually write.


class Crawler:
    """Breadth-first, same-domain crawler used to feed the SEO audit.

    Organized into four groups of methods, each with one job:
      - pure helpers (URL logic, no I/O)      -> easy to unit test directly
      - extraction methods (parse a soup)      -> easy to unit test with canned HTML
      - robots.txt handling                    -> async, non-blocking, injectable in tests
      - orchestration (crawl / check_sitemap)   -> ties the above together
    """

    def __init__(self, start_url: str, max_pages: int = 20, concurrency: int = 5,
                 timeout: float = 10.0, delay: float = 0.0):
        self.start_url = start_url.rstrip("/")
        parsed = urlparse(self.start_url)
        self.domain = parsed.netloc
        self.scheme = parsed.scheme
        self.max_pages = max_pages
        self.timeout = timeout
        self.delay = delay  # seconds to pause after each request (rate limiting)
        self.semaphore = asyncio.Semaphore(concurrency)
        self.visited = set()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.results = []
        self.robots = None
        self._robots_loaded = False

    # ------------------------------------------------------------------
    # Pure helpers — no network, no parsing, trivially unit-testable
    # ------------------------------------------------------------------

    def _same_domain(self, url: str) -> bool:
        return urlparse(url).netloc == self.domain

    @staticmethod
    def normalize_link(base_url: str, href: str):
        """Resolve href against base_url into an absolute http(s) URL.

        Returns None for non-navigable links (empty, mailto:, tel:, javascript:,
        pure fragments) instead of a URL, so callers can filter with a simple
        truthiness check.
        """
        if not href:
            return None
        href = href.strip()
        if not href or href.startswith(("mailto:", "javascript:", "tel:", "#")):
            return None
        absolute = urljoin(base_url, href.split("#")[0])
        if not absolute.startswith(("http://", "https://")):
            return None
        return absolute

    # ------------------------------------------------------------------
    # Extraction — each method reads one thing off a BeautifulSoup object.
    # None of these touch the network, so tests can feed them raw HTML
    # directly without mocking anything.
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_title(soup):
        tag = soup.find("title")
        return tag.get_text(strip=True) if tag else None

    @staticmethod
    def _extract_meta_description(soup):
        tag = soup.find("meta", attrs={"name": "description"})
        return tag["content"].strip() if tag and tag.get("content") else None

    @staticmethod
    def _extract_h1(soup):
        h1_tags = soup.find_all("h1")
        text = h1_tags[0].get_text(strip=True) if h1_tags else None
        return len(h1_tags), text

    @staticmethod
    def _extract_canonical(soup):
        tag = soup.find("link", rel="canonical")
        return tag.get("href") if tag else None

    @staticmethod
    def _extract_meta_robots(soup):
        tag = soup.find("meta", attrs={"name": "robots"})
        return tag.get("content") if tag else None

    @staticmethod
    def _extract_viewport(soup) -> bool:
        return soup.find("meta", attrs={"name": "viewport"}) is not None

    @staticmethod
    def _extract_images(soup):
        images = soup.find_all("img")
        missing_alt = sum(1 for img in images if not img.get("alt"))
        return len(images), missing_alt

    @staticmethod
    def _extract_text(soup) -> str:
        return soup.get_text(separator=" ", strip=True)

    @staticmethod
    def _word_count(text: str) -> int:
        return len(text.split())

    @staticmethod
    def _content_hash(text: str):
        return hashlib.md5(text.encode("utf-8")).hexdigest() if text else None

    @staticmethod
    def _extract_structured_data(soup):
        blocks = soup.find_all("script", attrs={"type": "application/ld+json"})
        return [block.string for block in blocks if block.string]

    @staticmethod
    def _extract_links(soup, base_url):
        """Return every navigable absolute link found on the page (no domain filtering)."""
        links = []
        for a in soup.find_all("a", href=True):
            normalized = Crawler.normalize_link(base_url, a["href"])
            if normalized:
                links.append(normalized)
        return links

    # ------------------------------------------------------------------
    # Duplicate detection / queue management
    # ------------------------------------------------------------------

    def _mark_visited(self, url: str) -> bool:
        """Add url to the visited set. Returns True if it was newly added,
        False if it had already been visited (i.e. this would be a duplicate)."""
        if url in self.visited:
            return False
        self.visited.add(url)
        return True

    def _should_enqueue(self, url: str) -> bool:
        return (
            url not in self.visited
            and self._same_domain(url)
            and self.is_allowed(url)
        )

    # ------------------------------------------------------------------
    # robots.txt — loaded asynchronously so it never blocks the event loop.
    # (The original version used RobotFileParser.read(), which does a
    # synchronous, blocking network call — a real problem inside an async
    # web app, since it would stall every other in-flight request on the
    # server while robots.txt loads. This version fetches it with httpx
    # and feeds the text into the parser instead.)
    # ------------------------------------------------------------------

    async def _ensure_robots_loaded(self, client: httpx.AsyncClient):
        if self._robots_loaded:
            return
        self.robots = await self._fetch_robots(client)
        self._robots_loaded = True

    async def _fetch_robots(self, client: httpx.AsyncClient):
        robots_url = f"{self.scheme}://{self.domain}/robots.txt"
        parser = RobotFileParser()
        parser.set_url(robots_url)
        try:
            resp = await client.get(robots_url, timeout=self.timeout, follow_redirects=True)
            parser.parse(resp.text.splitlines() if resp.status_code < 400 else [])
            return parser
        except Exception:
            return None  # unreachable robots.txt -> don't block the crawl on it

    def is_allowed(self, url: str) -> bool:
        if self.robots is None:
            return True
        try:
            return self.robots.can_fetch(ROBOTS_TOKEN, url)
        except Exception:
            return True

    # ------------------------------------------------------------------
    # Fetching — one request, with concurrency capping (semaphore) and
    # rate limiting (delay after each request, before the semaphore slot
    # is released for the next one).
    # ------------------------------------------------------------------

    async def _fetch(self, client: httpx.AsyncClient, url: str):
        async with self.semaphore:
            start = time.perf_counter()
            try:
                resp = await client.get(url, timeout=self.timeout, follow_redirects=True)
                error = None
            except Exception as exc:
                resp = None
                error = str(exc)
            elapsed_ms = round((time.perf_counter() - start) * 1000)

            if self.delay:
                await asyncio.sleep(self.delay)

            return resp, elapsed_ms, error

    # ------------------------------------------------------------------
    # Page processing — orchestrates the extraction methods above into
    # one page-data dict. This is the only place that needs a live
    # response object; everything it delegates to is independently testable.
    # ------------------------------------------------------------------

    def _process_page(self, url: str, resp, elapsed_ms: int, error):
        data = {
            "url": url,
            "status_code": resp.status_code if resp else None,
            "response_time_ms": elapsed_ms,
            "error": error,
            "links_found": [],
        }

        content_type = resp.headers.get("content-type", "") if resp else ""
        if resp is None or "text/html" not in content_type:
            return data

        soup = BeautifulSoup(resp.text, "lxml")

        data["title"] = self._extract_title(soup)
        data["meta_description"] = self._extract_meta_description(soup)
        data["h1_count"], data["h1_text"] = self._extract_h1(soup)
        data["canonical"] = self._extract_canonical(soup)
        data["meta_robots"] = self._extract_meta_robots(soup)
        data["has_viewport"] = self._extract_viewport(soup)
        data["image_count"], data["images_missing_alt"] = self._extract_images(soup)

        text = self._extract_text(soup)
        data["word_count"] = self._word_count(text)
        data["content_hash"] = self._content_hash(text)

        data["structured_data_raw"] = self._extract_structured_data(soup)
        data["is_https"] = url.startswith("https://")

        links = self._extract_links(soup, url)
        data["links_found"] = links
        data["internal_links"] = sum(1 for link in links if self._same_domain(link))
        data["external_links"] = sum(1 for link in links if not self._same_domain(link))

        return data

    # ------------------------------------------------------------------
    # Crawl orchestration
    # ------------------------------------------------------------------

    async def crawl(self):
        await self.queue.put(self.start_url)
        self._mark_visited(self.start_url)

        async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}) as client:
            await self._ensure_robots_loaded(client)

            while not self.queue.empty() and len(self.results) < self.max_pages:
                batch = await self._dequeue_batch()
                responses = await asyncio.gather(*(self._fetch(client, url) for url in batch))

                for url, (resp, elapsed_ms, error) in zip(batch, responses):
                    page_data = self._process_page(url, resp, elapsed_ms, error)
                    self.results.append(page_data)
                    await self._discover_links(page_data, resp)

        return self.results

    async def _dequeue_batch(self, batch_size: int = 10):
        batch = []
        while (
            not self.queue.empty()
            and len(batch) < batch_size
            and (len(self.results) + len(batch)) < self.max_pages
        ):
            batch.append(await self.queue.get())
        return batch

    async def _discover_links(self, page_data: dict, resp):
        content_type = resp.headers.get("content-type", "") if resp else ""
        if resp is None or "text/html" not in content_type:
            return
        for link in page_data["links_found"]:
            if self._should_enqueue(link) and len(self.visited) < self.max_pages * 3:
                self._mark_visited(link)
                await self.queue.put(link)

    # ------------------------------------------------------------------
    # Sitemap checking
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_sitemap_xml(content: bytes):
        """Parse raw sitemap XML bytes. Returns (is_index, urls).
        Raises xml.etree.ElementTree.ParseError on malformed XML — deliberately
        not swallowed here, so callers decide how to report it."""
        root = ET.fromstring(content)
        tag = root.tag
        namespace = ""
        if "}" in tag:
            namespace, tag = tag[1:].split("}", 1)
            namespace = "{" + namespace + "}"

        urls = [el.text for el in root.iter(f"{namespace}loc") if el.text]
        is_index = tag == "sitemapindex"
        return is_index, urls

    async def check_sitemap(self, max_urls: int = 50):
        sitemap_url = f"{self.scheme}://{self.domain}/sitemap.xml"
        result = {
            "sitemap_url": sitemap_url,
            "found": False,
            "is_index": False,
            "url_count": 0,
            "broken_urls": [],
            "error": None,
        }

        async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}) as client:
            try:
                resp = await client.get(sitemap_url, timeout=self.timeout, follow_redirects=True)
            except Exception as exc:
                result["error"] = f"Could not fetch sitemap.xml: {exc}"
                return result

            if resp.status_code >= 400:
                result["error"] = f"sitemap.xml returned status {resp.status_code}"
                return result

            result["found"] = True

            try:
                is_index, urls = self._parse_sitemap_xml(resp.content)
            except ET.ParseError as exc:
                result["error"] = f"sitemap.xml is not valid XML: {exc}"
                return result

            result["is_index"] = is_index

            if is_index:
                nested_urls = []
                for sub_url in urls[:5]:
                    try:
                        sub_resp = await client.get(sub_url, timeout=self.timeout, follow_redirects=True)
                        _, nested = self._parse_sitemap_xml(sub_resp.content)
                        nested_urls.extend(nested)
                    except Exception:
                        continue
                urls = nested_urls

            urls = urls[:max_urls]
            result["url_count"] = len(urls)

            responses = await asyncio.gather(*(self._fetch(client, u) for u in urls))
            for u, (page_resp, elapsed_ms, error) in zip(urls, responses):
                status = page_resp.status_code if page_resp else None
                if error or status is None or status >= 400:
                    result["broken_urls"].append({"url": u, "status": status, "error": error})

        return result