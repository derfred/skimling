"""What the tools do: Feedly's responses turned into compact rows and readable markdown."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Awaitable, Callable

from .config import get_settings
from .content import FetchError, fetch_article, plain, to_markdown
from .feedly import FeedlyClient, FeedlyError

log = logging.getLogger(__name__)

SUMMARY_CHARS = 240
# Below this much text, Feedly holds a teaser rather than the article: fetch the original page.
SHORT_CONTENT_CHARS = 1500
MARK_ACTIONS = {"read": "markAsRead", "unread": "keepUnread", "saved": "markAsSaved", "unsaved": "markAsUnsaved"}


def _iso(ms: int | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="minutes") if ms else None


def _ms(value: str) -> int:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def entry_url(entry: dict) -> str | None:
    if entry.get("canonicalUrl"):
        return entry["canonicalUrl"]
    for alt in entry.get("alternate") or []:
        if alt.get("href"):
            return alt["href"]
    origin_id = entry.get("originId") or ""
    return origin_id if origin_id.startswith("http") else None


def entry_html(entry: dict) -> str:
    """The fullest body Feedly has: full content (Feedly's extraction), content, then summary."""
    for key in ("fullContent", "content", "summary"):
        value = entry.get(key)
        body = value.get("content") if isinstance(value, dict) else value
        if body:
            return body
    return ""


def row(entry: dict) -> dict:
    body = entry_html(entry)
    return {
        "id": entry["id"],
        "title": plain(entry.get("title") or "(untitled)"),
        "source": (entry.get("origin") or {}).get("title"),
        "published": _iso(entry.get("published") or entry.get("crawled")),
        "url": entry_url(entry),
        "summary": plain(body, SUMMARY_CHARS),
        "saved": any(t.get("id", "").endswith("/tag/global.saved") for t in entry.get("tags") or []),
    }


@dataclass
class Skim:
    feedly: FeedlyClient
    fetch: Callable[[str], Awaitable[str]]

    async def _stream(self, category: str | None) -> tuple[str, str]:
        """(stream id, label) for a category label, a full stream id, or everything."""
        if not category or category.lower() in ("all", "global.all"):
            return await self.feedly.all_stream(), "all"
        if category.lower() in ("saved", "read later", "global.saved"):
            return await self.feedly.saved_stream(), "saved"
        if category.startswith(("user/", "feed/")):
            return category, category
        cats = await self.feedly.categories()
        for c in cats:
            if (c.get("label") or "").lower() == category.lower():
                return c["id"], c["label"]
        labels = ", ".join(c.get("label", "?") for c in cats) or "none"
        raise FeedlyError(f"No Feedly category {category!r}. Categories: {labels}.")

    async def categories(self) -> dict:
        cats = await self.feedly.categories()
        counts = await self.feedly.unread_counts()
        all_id = await self.feedly.all_stream()
        return {
            "unread_total": counts.get(all_id, 0),
            "categories": [{"label": c.get("label"), "id": c["id"], "unread": counts.get(c["id"], 0)} for c in cats],
        }

    async def list_entries(self, category: str | None = None, *, limit: int = 20, unread_only: bool = True,
                           newer_than: str | None = None, continuation: str | None = None) -> dict:
        stream_id, label = await self._stream(category)
        data = await self.feedly.stream_contents(
            stream_id, count=limit, unread_only=unread_only, continuation=continuation,
            newer_than_ms=_ms(newer_than) if newer_than else None)
        items = [row(e) for e in data.get("items", [])]
        log.info("listed entries", extra={"stream": label, "entries": len(items), "unread_only": unread_only})
        out = {"category": label, "entries": items, "continuation": data.get("continuation")}
        if unread_only:
            out["unread_in_category"] = (await self.feedly.unread_counts()).get(stream_id)
        return out

    async def get_entry(self, entry_id: str, *, fetch_original: bool | None = None,
                        max_chars: int = 40_000) -> dict:
        found = await self.feedly.entries([entry_id])
        if not found:
            raise FeedlyError(f"No Feedly entry {entry_id!r}.")
        entry = found[0]
        info = row(entry)
        body = to_markdown(entry_html(entry))
        source = "feedly"
        note = None
        url = info["url"]
        want_original = fetch_original if fetch_original is not None else len(body) < SHORT_CONTENT_CHARS
        if want_original and url:
            try:
                original = await self.fetch(url)
                if fetch_original or len(original) > len(body):
                    body, source = original, "original page"
            except FetchError as e:
                note = f"Original page not fetched ({e}); this is Feedly's text."
                log.warning("original fetch failed", extra={"url": url, "error": str(e)})
        truncated = len(body) > max_chars
        if truncated:
            body = body[:max_chars].rsplit("\n", 1)[0] + "\n\n[…truncated]"
        header = [f"# {info['title']}", ""]
        meta = " · ".join(x for x in (info["source"], entry.get("author"), info["published"]) if x)
        if meta:
            header.append(f"*{meta}*")
        if url:
            header.append(f"<{url}>")
        markdown = "\n".join(header) + "\n\n" + body
        return {**{k: info[k] for k in ("id", "title", "source", "published", "url")},
                "author": entry.get("author"), "unread": entry.get("unread"), "text_from": source,
                "truncated": truncated, **({"note": note} if note else {}), "markdown": markdown}

    async def mark(self, entry_ids: list[str], as_: str) -> dict:
        if as_ not in MARK_ACTIONS:
            raise FeedlyError(f"mark as one of {', '.join(MARK_ACTIONS)}, not {as_!r}.")
        if not entry_ids:
            return {"marked": 0}
        await self.feedly.mark(MARK_ACTIONS[as_], entry_ids)
        log.info("marked entries", extra={"as": as_, "entries": len(entry_ids)})
        return {"marked": len(entry_ids), "as": as_}

    async def status(self) -> dict:
        p = await self.feedly.profile()
        return {"ok": True, "account": p.get("fullName") or p.get("givenName"), "plan": p.get("product"),
                "rate_limit": self.feedly.rate.as_dict()}

    async def aclose(self) -> None:
        await self.feedly.aclose()


@lru_cache
def get_skim() -> Skim:
    s = get_settings()

    async def fetch(url: str) -> str:
        return await fetch_article(url, timeout=s.fetch_timeout, max_bytes=s.fetch_max_bytes)

    return Skim(FeedlyClient(s.feedly_token, s.feedly_api_url), fetch)
