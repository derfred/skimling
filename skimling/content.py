"""Article text: Miniflux's HTML to markdown, and the original page when Miniflux holds only a summary."""

from __future__ import annotations

import asyncio
import html
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx
import trafilatura
from markdownify import markdownify

MAX_REDIRECTS = 5
_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")
_BLANKS = re.compile(r"\n{3,}")
_NOT_TEXT = re.compile(r"<(script|style|iframe|noscript)\b.*?</\1\s*>", re.S | re.I)


class FetchError(Exception):
    pass


def to_markdown(fragment: str) -> str:
    md = markdownify(_NOT_TEXT.sub("", fragment or ""), heading_style="ATX", bullets="-")
    return _BLANKS.sub("\n\n", md).strip()


def plain(fragment: str, limit: int | None = None) -> str:
    text = _SPACE.sub(" ", html.unescape(_TAGS.sub(" ", _NOT_TEXT.sub("", fragment or "")))).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0] + "…"
    return text


async def _check_public(url: str) -> None:
    """Refuse anything but http(s) to a public address: the server runs inside the cluster."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError(f"not an http(s) URL: {url}")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, parts.port or 443,
                                                             type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchError(f"cannot resolve {parts.hostname}: {e}") from e
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise FetchError(f"refusing to fetch {parts.hostname}: not a public address")


async def fetch_article(url: str, *, timeout: float = 15.0, max_bytes: int = 5 * 1024 * 1024,
                        transport: httpx.AsyncBaseTransport | None = None) -> str:
    """The main text of a web page as markdown. Follows redirects, checking each hop."""
    async with httpx.AsyncClient(timeout=timeout, transport=transport, follow_redirects=False,
                                 headers={"User-Agent": "Mozilla/5.0 (compatible; skimling)"}) as http:
        for _ in range(MAX_REDIRECTS + 1):
            if transport is None:  # tests pass a mock transport and fake hosts
                await _check_public(url)
            async with http.stream("GET", url) as r:
                if r.is_redirect and "location" in r.headers:
                    url = urljoin(url, r.headers["location"])
                    continue
                if r.status_code >= 400:
                    raise FetchError(f"{url}: HTTP {r.status_code}")
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise FetchError(f"{url}: page larger than {max_bytes} bytes")
                page = body.decode(r.encoding or "utf-8", errors="replace")
                break
        else:
            raise FetchError(f"{url}: too many redirects")
    text = await asyncio.to_thread(trafilatura.extract, page, url=url, output_format="markdown",
                                   include_links=True, include_images=False, include_tables=True)
    if not text:
        raise FetchError(f"{url}: no article text found")
    return text.strip()
