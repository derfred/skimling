"""What the tools do: Miniflux's responses turned into compact rows and readable markdown."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Awaitable, Callable

from .config import get_settings
from .content import FetchError, fetch_article, plain, to_markdown
from .miniflux import MAX_LIMIT, MinifluxClient, MinifluxError, NotFound

log = logging.getLogger(__name__)

SUMMARY_CHARS = 240
MAX_PAGE = 100  # rows per page; Miniflux allows more, context does not
# Below this much text, Miniflux holds a teaser rather than the article: fetch the original page.
SHORT_CONTENT_CHARS = 1500
MARK_CHANGES = {"read": {"status": "read"}, "unread": {"status": "unread"},
                "saved": {"starred": True}, "unsaved": {"starred": False}}


def _datetime(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as e:
        raise MinifluxError(f"Not an ISO date/time: {value!r}.") from e
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _epoch(value: str) -> int:
    return int(_datetime(value).timestamp())


@dataclass
class Cursor:
    """Where a page ended: the last entry's publication second, and the entries of that second
    already shown. Not an offset, because marking a page read would shift the unread entries and
    the next offset would skip some."""
    second: int
    seen: list[int]

    def __str__(self) -> str:
        return f"{self.second}:{','.join(map(str, self.seen))}"

    @classmethod
    def parse(cls, value: str) -> Cursor:
        try:
            second, _, seen = value.partition(":")
            return cls(int(second), [int(i) for i in seen.split(",")])
        except ValueError as e:
            raise MinifluxError(f"Not a continuation from a previous result: {value!r}.") from e


def row(entry: dict) -> dict:
    return {
        "id": entry["id"],
        "title": plain(entry.get("title") or "(untitled)"),
        "source": (entry.get("feed") or {}).get("title"),
        "published": _datetime(entry["published_at"]).astimezone(timezone.utc).isoformat(timespec="minutes"),
        "url": entry.get("url") or None,
        "summary": plain(entry.get("content") or "", SUMMARY_CHARS),
        "saved": bool(entry.get("starred")),
    }


@dataclass
class Skim:
    miniflux: MinifluxClient
    fetch: Callable[[str], Awaitable[str]]

    async def _filter(self, category: str | None) -> tuple[dict, str]:
        """(entry filter, label) for a category title or id, "saved", or everything.

        Titles win over keywords and ids: Miniflux names a new account's category "All".
        """
        if not category:
            return {}, "all subscriptions"
        cats = await self.miniflux.categories()
        for c in cats:
            if c["title"].lower() == category.lower():
                return {"category_id": c["id"]}, c["title"]
        for c in cats:
            if str(c["id"]) == category:
                return {"category_id": c["id"]}, c["title"]
        if category.lower() == "all":
            return {}, "all subscriptions"
        if category.lower() in ("saved", "starred"):
            return {"starred_only": True}, "saved"
        titles = ", ".join(c["title"] for c in cats) or "none"
        raise MinifluxError(f"No Miniflux category {category!r}. Categories: {titles}.")

    async def categories(self) -> dict:
        cats = [{"label": c["title"], "id": c["id"], "unread": c.get("total_unread") or 0}
                for c in await self.miniflux.categories()]
        return {"unread_total": sum(c["unread"] for c in cats), "categories": cats}

    async def list_entries(self, category: str | None = None, *, limit: int = 20,
                           newer_than: str | None = None, continuation: str | None = None) -> dict:
        """Unread entries."""
        where, label = await self._filter(category)
        where["unread_only"] = True
        out, total = await self._page(where, label, limit, newer_than, continuation)
        if newer_than or continuation:  # then total counts only what these let through
            total = (await self.miniflux.entries(limit=1, **where))["total"]
        return {**out, "unread_in_category": total}

    async def list_saved(self, *, limit: int = 20, continuation: str | None = None) -> dict:
        out, _ = await self._page({"starred_only": True}, "saved", limit, None, continuation)
        return out

    async def _page(self, where: dict, label: str, limit: int, newer_than: str | None,
                    continuation: str | None) -> tuple[dict, int]:
        """(one page of rows with its continuation, Miniflux's total for the query)."""
        limit = max(1, min(limit, MAX_PAGE))
        cursor = Cursor.parse(continuation) if continuation else None
        seen = cursor.seen if cursor else []
        if len(seen) >= MAX_LIMIT:
            raise MinifluxError(f"More than {MAX_LIMIT} entries published in the same second; "
                                "use newer_than or a category to narrow the list.")
        data = await self.miniflux.entries(
            limit=limit + len(seen), **where,
            published_after=_epoch(newer_than) if newer_than else None,
            published_before=cursor.second + 1 if cursor else None)
        found = data["entries"] or []
        fresh = [e for e in found if e["id"] not in seen]
        page = fresh[:limit]
        next_ = None
        if page and (len(fresh) > limit or data["total"] > len(found)):
            second = _epoch(page[-1]["published_at"])
            shown = [e["id"] for e in page if _epoch(e["published_at"]) == second]
            if cursor and cursor.second == second:
                shown = seen + shown
            next_ = str(Cursor(second, shown))
        log.info("listed entries", extra={"category": label, "entries": len(page)})
        return {"category": label, "entries": [row(e) for e in page], "continuation": next_}, data["total"]

    async def get_entry(self, entry_id: int, *, fetch_original: bool | None = None,
                        max_chars: int = 40_000) -> dict:
        try:
            entry = await self.miniflux.entry(entry_id)
        except NotFound as e:
            raise MinifluxError(f"No Miniflux entry {entry_id}.") from e
        info = row(entry)
        body = to_markdown(entry.get("content") or "")
        source = "miniflux"
        note = None
        url = info["url"]
        want_original = fetch_original if fetch_original is not None else len(body) < SHORT_CONTENT_CHARS
        if want_original and url:
            try:
                original = await self.fetch(url)
                if fetch_original or len(original) > len(body):
                    body, source = original, "original page"
            except FetchError as e:
                note = f"Original page not fetched ({e}); this is Miniflux's text."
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
                "author": entry.get("author") or None, "unread": entry.get("status") == "unread", "text_from": source,
                "truncated": truncated, **({"note": note} if note else {}), "markdown": markdown}

    async def mark(self, entry_ids: list[int], as_: str) -> dict:
        if as_ not in MARK_CHANGES:
            raise MinifluxError(f"mark as one of {', '.join(MARK_CHANGES)}, not {as_!r}.")
        if not entry_ids:
            return {"marked": 0}
        await self.miniflux.update_entries(entry_ids, MARK_CHANGES[as_])
        log.info("marked entries", extra={"as": as_, "entries": len(entry_ids)})
        return {"marked": len(entry_ids), "as": as_}

    async def status(self) -> dict:
        me = await self.miniflux.me()
        return {"ok": True, "account": me.get("username"), "miniflux_version": await self.miniflux.version()}

    async def aclose(self) -> None:
        await self.miniflux.aclose()


@lru_cache
def get_skim() -> Skim:
    s = get_settings()

    async def fetch(url: str) -> str:
        return await fetch_article(url, timeout=s.fetch_timeout, max_bytes=s.fetch_max_bytes)

    return Skim(MinifluxClient(s.miniflux_token, s.miniflux_url), fetch)
