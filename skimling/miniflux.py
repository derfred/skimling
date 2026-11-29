"""A small async client for the Miniflux API (v1): the calls skimling needs, nothing more.

Docs: https://miniflux.app/docs/api.html. Every call carries an API key as X-Auth-Token. Needs
Miniflux 2.3.2 or newer, which can star entries in bulk through PUT /v1/entries.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

MAX_LIMIT = 1000  # entries per call; Miniflux silently caps anything above


class MinifluxError(Exception):
    """A Miniflux call failed. The message is meant for the user."""


class TokenRejected(MinifluxError):
    pass


class NotFound(MinifluxError):
    pass


@dataclass
class MinifluxClient:
    token: str
    base_url: str
    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = 20.0
    _http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport, timeout=self.timeout,
                headers={"X-Auth-Token": self.token, "User-Agent": "skimling"})
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _request(self, method: str, path: str, **kwargs):
        if not self.base_url:
            raise MinifluxError("MINIFLUX_URL is not set on the skimling server.")
        if not self.token:
            raise TokenRejected("MINIFLUX_API_TOKEN is not set on the skimling server.")
        try:
            r = await self._client().request(method, path, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise MinifluxError(f"Miniflux unreachable: {e or type(e).__name__}") from e
        if r.status_code == 401:
            raise TokenRejected(
                "Miniflux rejected the API key. Create a new one in Miniflux under Settings > API Keys "
                "and update the skimling secret.")
        if r.status_code == 404:
            raise NotFound(f"Miniflux {method} {path}: not found")
        if not r.is_success:
            raise MinifluxError(f"Miniflux {method} {path} failed: HTTP {r.status_code} {r.text[:200]}")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError as e:  # a login page in front of Miniflux, say
            raise MinifluxError(f"Miniflux {method} {path}: the answer is not JSON; check MINIFLUX_URL.") from e

    # --- calls -----------------------------------------------------------------------------------

    async def me(self) -> dict:
        return await self._request("GET", "/v1/me")

    async def version(self) -> str | None:
        return (await self._request("GET", "/v1/version")).get("version")

    async def categories(self) -> list[dict]:
        """With feed_count and total_unread."""
        return await self._request("GET", "/v1/categories", params={"counts": "true"}) or []

    async def entries(self, *, limit: int, category_id: int | None = None, unread_only: bool = False,
                      starred_only: bool = False, published_after: int | None = None,
                      published_before: int | None = None) -> dict:
        """{"total", "entries"}, newest first. The published_* bounds are exclusive epoch seconds;
        total counts every match, not just the ones returned."""
        params: dict = {"order": "published_at", "direction": "desc", "limit": max(1, min(limit, MAX_LIMIT))}
        if unread_only:
            params["status"] = "unread"
        if starred_only:
            params["starred"] = "true"
        if category_id is not None:
            params["category_id"] = category_id
        if published_after is not None:
            params["published_after"] = published_after
        if published_before is not None:
            params["published_before"] = published_before
        return await self._request("GET", "/v1/entries", params=params)

    async def entry(self, entry_id: int) -> dict:
        return await self._request("GET", f"/v1/entries/{entry_id}")

    async def update_entries(self, entry_ids: list[int], change: dict) -> None:
        """change: {"status": "read" | "unread"} or {"starred": bool}. Unknown ids are ignored."""
        await self._request("PUT", "/v1/entries", json={"entry_ids": entry_ids, **change})
