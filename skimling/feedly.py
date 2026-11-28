"""A small async client for the Feedly Cloud API (v3): the calls skimling needs, nothing more.

Docs: https://developer.feedly.com/. Every call carries the developer token as a bearer token.
Stream IDs look like user/<user id>/category/<label or uuid>; global.all is every subscription,
user/<user id>/tag/global.saved the "Read Later" list.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

MAX_PAGE = 100  # entries per streams/contents call we ask for; Feedly allows more, context does not


class FeedlyError(Exception):
    """A Feedly call failed. The message is meant for the user."""


class TokenRejected(FeedlyError):
    pass


class RateLimited(FeedlyError):
    pass


@dataclass
class RateLimit:
    count: int | None = None
    limit: int | None = None
    reset_at: float | None = None  # epoch seconds

    def as_dict(self) -> dict:
        return {"used": self.count, "limit": self.limit,
                "resets_in_s": round(self.reset_at - time.time()) if self.reset_at else None}


@dataclass
class FeedlyClient:
    token: str
    base_url: str = "https://cloud.feedly.com/v3"
    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = 20.0
    rate: RateLimit = field(default_factory=RateLimit)
    _user_id: str | None = None
    _http: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport, timeout=self.timeout,
                headers={"Authorization": f"Bearer {self.token}", "User-Agent": "skimling"})
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def _request(self, method: str, path: str, **kwargs):
        if not self.token:
            raise TokenRejected("FEEDLY_ACCESS_TOKEN is not set on the skimling server.")
        try:
            r = await self._client().request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise FeedlyError(f"Feedly unreachable: {e}") from e
        self._note_rate(r)
        if r.status_code == 401:
            raise TokenRejected(
                "Feedly rejected the access token (developer tokens expire). Generate a new one at "
                "https://feedly.com/v3/auth/dev and update the skimling secret.")
        if r.status_code == 429:
            raise RateLimited(f"Feedly rate limit reached ({self.rate.as_dict()}). Try again later.")
        if r.status_code >= 400:
            raise FeedlyError(f"Feedly {method} {path} failed: HTTP {r.status_code} {r.text[:200]}")
        return r.json() if r.content else None

    def _note_rate(self, r: httpx.Response) -> None:
        def num(name: str) -> int | None:
            v = r.headers.get(name)
            return int(v) if v and v.isdigit() else None
        count, limit, reset = num("X-RateLimit-Count"), num("X-RateLimit-Limit"), num("X-RateLimit-Reset")
        if count is not None:
            self.rate.count = count
        if limit is not None:
            self.rate.limit = limit
        if reset is not None:
            self.rate.reset_at = time.time() + reset

    # --- calls -----------------------------------------------------------------------------------

    async def profile(self) -> dict:
        p = await self._request("GET", "/profile")
        self._user_id = p.get("id")
        return p

    async def user_id(self) -> str:
        if self._user_id is None:
            await self.profile()
        return self._user_id  # type: ignore[return-value]

    async def all_stream(self) -> str:
        return f"user/{await self.user_id()}/category/global.all"

    async def saved_stream(self) -> str:
        return f"user/{await self.user_id()}/tag/global.saved"

    async def categories(self) -> list[dict]:
        return await self._request("GET", "/categories") or []

    async def unread_counts(self) -> dict[str, int]:
        data = await self._request("GET", "/markers/counts") or {}
        return {c["id"]: c.get("count", 0) for c in data.get("unreadcounts", [])}

    async def stream_contents(self, stream_id: str, *, count: int = 20, unread_only: bool = True,
                              newer_than_ms: int | None = None, continuation: str | None = None) -> dict:
        params: dict = {"streamId": stream_id, "count": max(1, min(count, MAX_PAGE)),
                        "ranked": "newest", "unreadOnly": "true" if unread_only else "false"}
        if newer_than_ms is not None:
            params["newerThan"] = newer_than_ms
        if continuation:
            params["continuation"] = continuation
        return await self._request("GET", "/streams/contents", params=params) or {}

    async def entries(self, ids: list[str]) -> list[dict]:
        return await self._request("POST", "/entries/.mget", json=ids) or []

    async def mark(self, action: str, entry_ids: list[str]) -> None:
        """action: markAsRead, keepUnread, markAsSaved or markAsUnsaved."""
        await self._request("POST", "/markers", json={"action": action, "type": "entries", "entryIds": entry_ids})
