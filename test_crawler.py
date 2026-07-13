"""
Unit tests for crawler.py, organized to match the six core areas requested:
extraction accuracy, link normalization, duplicate detection, error handling,
robots.txt adherence, and rate limiting — plus sitemap XML parsing.

Run with:
    python -m unittest test_crawler.py -v

No real network calls are made anywhere in this file: httpx responses are
mocked, which is what makes these tests fast and deterministic.
"""

import asyncio
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from bs4 import BeautifulSoup

from crawler import Crawler


# ---------------------------------------------------------------------------
# Link normalization
# ---------------------------------------------------------------------------
class TestLinkNormalization(unittest.TestCase):
    def test_absolute_path_resolves_against_base(self):
        result = Crawler.normalize_link("https://site.com/blog/post", "/about")
        self.assertEqual(result, "https://site.com/about")

    def test_relative_parent_path_resolves_correctly(self):
        result = Crawler.normalize_link("https://site.com/blog/post", "../contact")
        self.assertEqual(result, "https://site.com/contact")

    def test_already_absolute_url_is_unchanged(self):
        result = Crawler.normalize_link("https://site.com/", "https://other.com/page")
        self.assertEqual(result, "https://other.com/page")

    def test_fragment_is_stripped(self):
        result = Crawler.normalize_link("https://site.com/", "/page#section")
        self.assertEqual(result, "https://site.com/page")

    def test_mailto_link_rejected(self):
        self.assertIsNone(Crawler.normalize_link("https://site.com/", "mailto:test@site.com"))

    def test_javascript_link_rejected(self):
        self.assertIsNone(Crawler.normalize_link("https://site.com/", "javascript:void(0)"))

    def test_tel_link_rejected(self):
        self.assertIsNone(Crawler.normalize_link("https://site.com/", "tel:+21612345678"))

    def test_pure_fragment_rejected(self):
        self.assertIsNone(Crawler.normalize_link("https://site.com/page", "#top"))

    def test_empty_href_rejected(self):
        self.assertIsNone(Crawler.normalize_link("https://site.com/", ""))


# ---------------------------------------------------------------------------
# Extraction accuracy
# ---------------------------------------------------------------------------
class TestExtractionAccuracy(unittest.TestCase):
    def setUp(self):
        html = """
        <html><head>
            <title>  My Page Title  </title>
            <meta name="description" content="  A short description.  ">
            <link rel="canonical" href="https://site.com/canonical/">
            <meta name="viewport" content="width=device-width">
            <meta name="robots" content="noindex, nofollow">
            <script type="application/ld+json">{"@type": "Article", "name": "Test"}</script>
        </head><body>
            <h1>Main heading</h1>
            <img src="a.png" alt="An image">
            <img src="b.png">
            <p>Some visible text content here for word counting purposes.</p>
            <a href="/about">About</a>
            <a href="https://external.com/page">External</a>
        </body></html>
        """
        self.soup = BeautifulSoup(html, "lxml")
        self.empty_soup = BeautifulSoup("<html><head></head><body></body></html>", "lxml")

    def test_title_extracted_and_stripped(self):
        self.assertEqual(Crawler._extract_title(self.soup), "My Page Title")

    def test_missing_title_returns_none(self):
        self.assertIsNone(Crawler._extract_title(self.empty_soup))

    def test_meta_description_extracted_and_stripped(self):
        self.assertEqual(Crawler._extract_meta_description(self.soup), "A short description.")

    def test_missing_meta_description_returns_none(self):
        self.assertIsNone(Crawler._extract_meta_description(self.empty_soup))

    def test_h1_count_and_text(self):
        count, text = Crawler._extract_h1(self.soup)
        self.assertEqual(count, 1)
        self.assertEqual(text, "Main heading")

    def test_missing_h1_returns_zero_and_none(self):
        count, text = Crawler._extract_h1(self.empty_soup)
        self.assertEqual(count, 0)
        self.assertIsNone(text)

    def test_canonical_extracted(self):
        self.assertEqual(Crawler._extract_canonical(self.soup), "https://site.com/canonical/")

    def test_meta_robots_extracted(self):
        self.assertEqual(Crawler._extract_meta_robots(self.soup), "noindex, nofollow")

    def test_viewport_detected_true(self):
        self.assertTrue(Crawler._extract_viewport(self.soup))

    def test_viewport_detected_false(self):
        self.assertFalse(Crawler._extract_viewport(self.empty_soup))

    def test_images_and_missing_alt_counted(self):
        count, missing = Crawler._extract_images(self.soup)
        self.assertEqual(count, 2)
        self.assertEqual(missing, 1)

    def test_word_count(self):
        text = Crawler._extract_text(self.soup)
        self.assertGreater(Crawler._word_count(text), 0)
        self.assertEqual(Crawler._word_count("one two three"), 3)

    def test_content_hash_deterministic_and_stable(self):
        h1 = Crawler._content_hash("same text")
        h2 = Crawler._content_hash("same text")
        h3 = Crawler._content_hash("different text")
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)

    def test_content_hash_none_for_empty_text(self):
        self.assertIsNone(Crawler._content_hash(""))

    def test_structured_data_block_extracted(self):
        blocks = Crawler._extract_structured_data(self.soup)
        self.assertEqual(len(blocks), 1)
        self.assertIn("Article", blocks[0])

    def test_no_structured_data_returns_empty_list(self):
        self.assertEqual(Crawler._extract_structured_data(self.empty_soup), [])

    def test_links_extracted_and_normalized(self):
        links = Crawler._extract_links(self.soup, "https://site.com/current-page")
        self.assertIn("https://site.com/about", links)
        self.assertIn("https://external.com/page", links)
        self.assertEqual(len(links), 2)


# ---------------------------------------------------------------------------
# Duplicate detection (visited-URL tracking)
# ---------------------------------------------------------------------------
class TestDuplicateDetection(unittest.TestCase):
    def setUp(self):
        self.crawler = Crawler("https://site.com", max_pages=10)

    def test_first_visit_returns_true(self):
        self.assertTrue(self.crawler._mark_visited("https://site.com/page"))

    def test_repeat_visit_returns_false(self):
        self.crawler._mark_visited("https://site.com/page")
        self.assertFalse(self.crawler._mark_visited("https://site.com/page"))

    def test_visited_urls_are_never_requeued(self):
        self.crawler._mark_visited("https://site.com/page")
        self.assertFalse(self.crawler._should_enqueue("https://site.com/page"))

    def test_unvisited_same_domain_url_should_enqueue(self):
        self.assertTrue(self.crawler._should_enqueue("https://site.com/new-page"))

    def test_offsite_url_should_not_enqueue(self):
        self.assertFalse(self.crawler._should_enqueue("https://other-domain.com/page"))

    def test_visited_set_grows_only_with_unique_urls(self):
        for _ in range(5):
            self.crawler._mark_visited("https://site.com/same")
        self.crawler._mark_visited("https://site.com/different")
        self.assertEqual(len(self.crawler.visited), 2)


# ---------------------------------------------------------------------------
# Robots.txt adherence
# ---------------------------------------------------------------------------
class TestRobotsAdherence(unittest.TestCase):
    def _crawler_with_rules(self, rules):
        crawler = Crawler("https://site.com")
        from urllib.robotparser import RobotFileParser
        parser = RobotFileParser()
        parser.parse(rules)
        crawler.robots = parser
        return crawler

    def test_disallowed_path_is_blocked(self):
        crawler = self._crawler_with_rules(["User-agent: *", "Disallow: /private/"])
        self.assertFalse(crawler.is_allowed("https://site.com/private/page"))

    def test_allowed_path_passes(self):
        crawler = self._crawler_with_rules(["User-agent: *", "Disallow: /private/"])
        self.assertTrue(crawler.is_allowed("https://site.com/public/page"))

    def test_user_agent_specific_disallow_is_respected(self):
        # Real robots.txt files declare a bare bot name, e.g. "Googlebot" —
        # not a full versioned UA string. This is what ROBOTS_TOKEN is for.
        crawler = self._crawler_with_rules([
            "User-agent: SimpleSEOAuditBot",
            "Disallow: /no-bots/",
            "User-agent: *",
            "Allow: /",
        ])
        self.assertFalse(crawler.is_allowed("https://site.com/no-bots/page"))

    def test_full_versioned_ua_string_would_not_have_matched(self):
        # Regression guard for the bug this suite caught: robotparser truncates
        # the passed useragent at "/" before comparing, so a rule written against
        # the full "Bot/1.0 (+url)" string can never match a bare-token useragent
        # (or vice versa) — the entry silently fails to apply and access falls
        # through to "no matching entry -> allowed", even though a Disallow was
        # clearly intended. This is exactly why crawler.py uses a bare
        # ROBOTS_TOKEN for matching instead of the full USER_AGENT header string.
        from urllib.robotparser import RobotFileParser
        parser = RobotFileParser()
        parser.parse([
            "User-agent: SimpleSEOAuditBot/1.0 (+internship project)",
            "Disallow: /no-bots/",
        ])
        mismatched_result = parser.can_fetch("SimpleSEOAuditBot", "https://site.com/no-bots/page")
        self.assertTrue(mismatched_result, "demonstrates the mismatch: wrongly 'allowed' despite the Disallow rule")

    def test_missing_robots_txt_allows_everything(self):
        crawler = Crawler("https://site.com")
        crawler.robots = None  # simulates robots.txt being unreachable
        self.assertTrue(crawler.is_allowed("https://site.com/anything"))

    def test_should_enqueue_respects_disallow(self):
        crawler = self._crawler_with_rules(["User-agent: *", "Disallow: /private/"])
        self.assertFalse(crawler._should_enqueue("https://site.com/private/page"))


# ---------------------------------------------------------------------------
# Error handling: 404, 500, timeouts, connection drops
# ---------------------------------------------------------------------------
class TestErrorHandling(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.crawler = Crawler("https://site.com")

    def test_404_is_recorded_as_a_valid_response_not_an_error(self):
        mock_resp = MagicMock(status_code=404, headers={"content-type": "text/html"}, text="<html></html>")
        page = self.crawler._process_page("https://site.com/missing", mock_resp, 42, None)
        self.assertEqual(page["status_code"], 404)
        self.assertIsNone(page["error"])

    def test_500_is_recorded_as_a_valid_response_not_an_error(self):
        mock_resp = MagicMock(status_code=500, headers={"content-type": "text/html"}, text="<html></html>")
        page = self.crawler._process_page("https://site.com/broken", mock_resp, 10, None)
        self.assertEqual(page["status_code"], 500)
        self.assertIsNone(page["error"])

    def test_connection_drop_produces_none_response_and_error_message(self):
        page = self.crawler._process_page("https://site.com/down", None, 0, "Connection refused")
        self.assertIsNone(page["status_code"])
        self.assertEqual(page["error"], "Connection refused")

    def test_non_html_content_type_skips_parsing(self):
        mock_resp = MagicMock(status_code=200, headers={"content-type": "application/pdf"}, text="")
        page = self.crawler._process_page("https://site.com/file.pdf", mock_resp, 20, None)
        self.assertEqual(page["status_code"], 200)
        self.assertNotIn("title", page)  # extraction never runs for non-HTML content

    async def test_fetch_catches_timeout_exception(self):
        mock_client = MagicMock()
        mock_client.get = AsyncMock(side_effect=httpx.TimeoutException("timed out"))
        resp, elapsed_ms, error = await self.crawler._fetch(mock_client, "https://site.com")
        self.assertIsNone(resp)
        self.assertIn("timed out", error)

    async def test_fetch_catches_connection_error(self):
        mock_client = MagicMock()
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("connection dropped"))
        resp, elapsed_ms, error = await self.crawler._fetch(mock_client, "https://site.com")
        self.assertIsNone(resp)
        self.assertIn("connection dropped", error)

    async def test_fetch_returns_response_on_success(self):
        mock_resp = MagicMock(status_code=200)
        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        resp, elapsed_ms, error = await self.crawler._fetch(mock_client, "https://site.com")
        self.assertIs(resp, mock_resp)
        self.assertIsNone(error)


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------
class TestRateLimiting(unittest.IsolatedAsyncioTestCase):
    async def test_delay_is_applied_after_a_successful_request(self):
        crawler = Crawler("https://site.com", delay=0.25)
        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=MagicMock(status_code=200))
        with patch("crawler.asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await crawler._fetch(mock_client, "https://site.com")
            mock_sleep.assert_called_once_with(0.25)

    async def test_no_delay_configured_skips_sleep_entirely(self):
        crawler = Crawler("https://site.com", delay=0.0)
        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=MagicMock(status_code=200))
        with patch("crawler.asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await crawler._fetch(mock_client, "https://site.com")
            mock_sleep.assert_not_called()

    async def test_delay_is_still_applied_after_a_failed_request(self):
        # rate limiting should hold even when a request errors out —
        # otherwise a broken/slow site would get hit faster, not slower.
        crawler = Crawler("https://site.com", delay=0.1)
        mock_client = MagicMock()
        mock_client.get = AsyncMock(side_effect=httpx.TimeoutException("timed out"))
        with patch("crawler.asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await crawler._fetch(mock_client, "https://site.com")
            mock_sleep.assert_called_once_with(0.1)

    async def test_concurrency_is_capped_by_semaphore(self):
        # With concurrency=1, only one _fetch can hold the semaphore at a time,
        # so a second call must wait — proven by tracking overlap.
        crawler = Crawler("https://site.com", concurrency=1, delay=0.0)
        active = []
        max_concurrent = []

        async def fake_get(*args, **kwargs):
            active.append(1)
            max_concurrent.append(len(active))
            await asyncio.sleep(0.01)
            active.pop()
            return MagicMock(status_code=200)

        mock_client = MagicMock()
        mock_client.get = fake_get

        await asyncio.gather(
            crawler._fetch(mock_client, "https://site.com/a"),
            crawler._fetch(mock_client, "https://site.com/b"),
        )
        self.assertEqual(max(max_concurrent), 1)


# ---------------------------------------------------------------------------
# Sitemap XML parsing
# ---------------------------------------------------------------------------
class TestSitemapParsing(unittest.TestCase):
    def test_flat_sitemap_parsed_as_non_index(self):
        xml_bytes = b"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <url><loc>https://site.com/a</loc></url>
            <url><loc>https://site.com/b</loc></url>
        </urlset>"""
        is_index, urls = Crawler._parse_sitemap_xml(xml_bytes)
        self.assertFalse(is_index)
        self.assertEqual(urls, ["https://site.com/a", "https://site.com/b"])

    def test_sitemap_index_detected_with_sub_sitemap_urls(self):
        xml_bytes = b"""<?xml version="1.0"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
            <sitemap><loc>https://site.com/sitemap1.xml</loc></sitemap>
            <sitemap><loc>https://site.com/sitemap2.xml</loc></sitemap>
        </sitemapindex>"""
        is_index, urls = Crawler._parse_sitemap_xml(xml_bytes)
        self.assertTrue(is_index)
        self.assertEqual(urls, ["https://site.com/sitemap1.xml", "https://site.com/sitemap2.xml"])

    def test_malformed_xml_raises_parse_error(self):
        with self.assertRaises(ET.ParseError):
            Crawler._parse_sitemap_xml(b"not xml at all <<<")

    def test_empty_urlset_returns_no_urls(self):
        xml_bytes = b"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>"""
        is_index, urls = Crawler._parse_sitemap_xml(xml_bytes)
        self.assertFalse(is_index)
        self.assertEqual(urls, [])


if __name__ == "__main__":
    unittest.main()