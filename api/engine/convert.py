"""HTML → Markdown conversion with boilerplate removal.

Uses trafilatura for main-content extraction, then markdownify
to produce clean Markdown. Falls back to raw markdownify if
trafilatura returns nothing.
"""

from __future__ import annotations

import logging
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlsplit

import markdownify
import trafilatura
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

MAX_URL_CHARS = 2048  # longer links break database indexes and are not real pages


def html_to_markdown(html: str, url: str = "", only_main_content: bool = True) -> str:
    """Convert raw HTML to LLM-ready Markdown.

    When only_main_content is True, trafilatura strips nav/ads/boilerplate
    before conversion, preserving the main article body.
    """
    if only_main_content:
        extracted = trafilatura.extract(
            html,
            url=url or None,
            include_comments=False,
            include_tables=True,
            no_fallback=False,
            output_format="markdown",
        )
        if extracted:
            log.debug("trafilatura extracted %d chars", len(extracted))
            return extracted

        log.debug("trafilatura returned empty, falling back to full markdownify")

    cleaned = _drop(html, "script", "style", "noscript", "template", "nav", "footer", "header", "aside")
    try:
        md = markdownify.markdownify(cleaned, heading_style=markdownify.ATX)
    except RecursionError:  # absurdly deep nesting: plain text beats a failed request
        md = BeautifulSoup(cleaned, "html.parser").get_text("\n", strip=True)
    return md.strip()


def _drop(html: str, *tags: str) -> str:
    """Remove elements *with their contents* (markdownify's strip keeps the text)."""
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(list(tags)):
        element.decompose()
    return str(soup)


def clean_html(html: str, url: str = "", only_main_content: bool = True) -> str:
    """HTML without scripts and, optionally, without boilerplate."""
    if only_main_content:
        extracted = trafilatura.extract(
            html, url=url or None, include_comments=False, include_tables=True, output_format="html"
        )
        if extracted:
            return extracted
    return _drop(html, "script", "style", "noscript", "template").strip()


def build_formats(html: str, url: str, formats: set[str], only_main_content: bool) -> dict:
    """The requested output formats (names already lower-cased)."""
    data: dict = {}
    if "markdown" in formats:
        data["markdown"] = html_to_markdown(html, url, only_main_content)
    if "html" in formats:
        data["html"] = clean_html(html, url, only_main_content)
    if "rawhtml" in formats:
        data["rawHtml"] = html
    if "links" in formats:
        data["links"] = extract_links(html, url)
    if "screenshot" in formats:
        data["screenshot"] = None  # not implemented
    return data


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "a":
            for attr, val in attrs:
                if attr == "href" and val:
                    self.links.append(val.strip())


def extract_links(html: str, base_url: str = "") -> list[str]:
    """Absolute http(s) links, de-duplicated and without fragments."""
    parser = _LinkParser()
    parser.feed(html)

    resolved = []
    for link in parser.links:
        if link.startswith("#"):
            continue
        try:
            absolute = urldefrag(urljoin(base_url, link)).url
            if len(absolute) <= MAX_URL_CHARS and urlsplit(absolute).scheme in ("http", "https"):
                resolved.append(absolute)
        except ValueError:  # e.g. an unclosed IPv6 bracket
            continue

    return list(dict.fromkeys(resolved))  # dedup, preserve order
