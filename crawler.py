import asyncio
import hashlib
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup


class Crawler:
    """Breadth-first, same-domain crawler used to feed the SEO audit."""

    def __init__(self, start_url: str, max_pages: int = 20, concurrency: int = 5, timeout: float = 10.0):
        self.start_url = start_url.rstrip("/")
        parsed = urlparse(self.start_url)
        self.domain = parsed.netloc
        self.scheme = parsed.scheme
        self.max_pages = max_pages
        self.timeout = timeout
        self.semaphore = asyncio.Semaphore(concurrency)
        self.visited = set()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.results = []
        self.robots = self._load_robots()

    def _load_robots(self):
        robots_url = f"{self.scheme}://{self.domain}/robots.txt"
        parser = RobotFileParser()
        try:
            parser.set_url(robots_url)
            parser.read()
            return parser
        except Exception:
            return None  # if robots.txt is unreachable, don't block the crawl on it

    def _allowed(self, url: str) -> bool:
        if self.robots is None:
            return True
        try:
            return self.robots.can_fetch("SimpleSEOAuditBot", url)
        except Exception:
            return True

    def _same_domain(self, url: str) -> bool:
        return urlparse(url).netloc == self.domain

    async def _fetch(self, client: httpx.AsyncClient, url: str):
        async with self.semaphore:
            start = time.perf_counter()
            try:
                resp = await client.get(url, timeout=self.timeout, follow_redirects=True)
                elapsed_ms = round((time.perf_counter() - start) * 1000)
                return resp, elapsed_ms, None
            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - start) * 1000)
                return None, elapsed_ms, str(exc)

    async def crawl(self):
        await self.queue.put(self.start_url)
        self.visited.add(self.start_url)

        headers = {"User-Agent": "SimpleSEOAuditBot/1.0 (+internship project)"}
        async with httpx.AsyncClient(headers=headers) as client:
            while not self.queue.empty() and len(self.results) < self.max_pages:
                batch = []
                while not self.queue.empty() and len(batch) < 10 and (len(self.results) + len(batch)) < self.max_pages:
                    batch.append(await self.queue.get())

                responses = await asyncio.gather(*(self._fetch(client, url) for url in batch))

                for url, (resp, elapsed_ms, error) in zip(batch, responses):
                    page_data = self._process_page(url, resp, elapsed_ms, error)
                    self.results.append(page_data)

                    content_type = resp.headers.get("content-type", "") if resp else ""
                    if resp is not None and "text/html" in content_type:
                        for link in page_data["links_found"]:
                            if (
                                link not in self.visited
                                and self._same_domain(link)
                                and self._allowed(link)
                                and len(self.visited) < self.max_pages * 3
                            ):
                                self.visited.add(link)
                                await self.queue.put(link)

        return self.results

    async def check_sitemap(self, max_urls: int = 50):
        """Fetch sitemap.xml (or a sitemap index) and flag any listed URL that's broken."""
        sitemap_url = f"{self.scheme}://{self.domain}/sitemap.xml"
        result = {
            "sitemap_url": sitemap_url,
            "found": False,
            "is_index": False,
            "url_count": 0,
            "broken_urls": [],
            "error": None,
        }

        headers = {"User-Agent": "SimpleSEOAuditBot/1.0 (+internship project)"}
        async with httpx.AsyncClient(headers=headers) as client:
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
                root = ET.fromstring(resp.content)
            except ET.ParseError as exc:
                result["error"] = f"sitemap.xml is not valid XML: {exc}"
                return result

            tag = root.tag
            namespace = ""
            if "}" in tag:
                namespace, tag = tag[1:].split("}", 1)
                namespace = "{" + namespace + "}"

            urls = []
            if tag == "sitemapindex":
                result["is_index"] = True
                sub_sitemaps = [el.text for el in root.iter(f"{namespace}loc") if el.text][:5]
                for sub_url in sub_sitemaps:
                    try:
                        sub_resp = await client.get(sub_url, timeout=self.timeout, follow_redirects=True)
                        sub_root = ET.fromstring(sub_resp.content)
                        urls.extend(el.text for el in sub_root.iter(f"{namespace}loc") if el.text)
                    except Exception:
                        continue
            else:
                urls = [el.text for el in root.iter(f"{namespace}loc") if el.text]

            urls = urls[:max_urls]
            result["url_count"] = len(urls)

            responses = await asyncio.gather(*(self._fetch(client, u) for u in urls))
            for u, (page_resp, elapsed_ms, error) in zip(urls, responses):
                status = page_resp.status_code if page_resp else None
                if error or status is None or status >= 400:
                    result["broken_urls"].append({"url": u, "status": status, "error": error})

        return result

    def _process_page(self, url, resp, elapsed_ms, error):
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

        title_tag = soup.find("title")
        data["title"] = title_tag.get_text(strip=True) if title_tag else None

        meta_desc = soup.find("meta", attrs={"name": "description"})
        data["meta_description"] = (
            meta_desc["content"].strip() if meta_desc and meta_desc.get("content") else None
        )

        h1_tags = soup.find_all("h1")
        data["h1_count"] = len(h1_tags)
        data["h1_text"] = h1_tags[0].get_text(strip=True) if h1_tags else None

        canonical = soup.find("link", rel="canonical")
        data["canonical"] = canonical.get("href") if canonical else None

        robots_meta = soup.find("meta", attrs={"name": "robots"})
        data["meta_robots"] = robots_meta.get("content") if robots_meta else None

        data["has_viewport"] = soup.find("meta", attrs={"name": "viewport"}) is not None

        images = soup.find_all("img")
        data["image_count"] = len(images)
        data["images_missing_alt"] = sum(1 for img in images if not img.get("alt"))

        text = soup.get_text(separator=" ", strip=True)
        data["word_count"] = len(text.split())
        data["content_hash"] = hashlib.md5(text.encode("utf-8")).hexdigest() if text else None

        ld_json_blocks = soup.find_all("script", attrs={"type": "application/ld+json"})
        data["structured_data_raw"] = [block.string for block in ld_json_blocks if block.string]

        data["is_https"] = url.startswith("https://")

        links = []
        for a in soup.find_all("a", href=True):
            href = urljoin(url, a["href"].split("#")[0])
            if href.startswith("http"):
                links.append(href)
        data["links_found"] = links
        data["internal_links"] = sum(1 for link in links if self._same_domain(link))
        data["external_links"] = sum(1 for link in links if not self._same_domain(link))

        return data