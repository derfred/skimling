"""MCP server (Streamable HTTP): the user's Feedly reading list in Claude conversations."""

from __future__ import annotations

import functools

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .content import FetchError
from .feedly import FeedlyError
from .skim import get_skim

mcp = MCPServer(
    name="Skimling",
    instructions=(
        "Skimling reads the user's Feedly: their RSS subscriptions, unread items and Read Later list.\n\n"
        "Skimming: list_unread gives compact rows (id, title, source, date, url, a short summary), "
        "newest first; pass category (a label from list_categories, or \"saved\") to narrow it, and "
        "continuation from the last result for the next page. Show the user titles and sources, not "
        "the raw JSON.\n\n"
        "Reading: get_entry(id) returns the article as markdown. When Feedly holds only a teaser it "
        "fetches the original page; text_from says which. That markdown can be passed as is to another "
        "tool, such as one that sends a document to the user's tablet.\n\n"
        "Marking: nothing is marked read by listing or reading. Call mark_entries(ids, \"read\") once "
        "the user is done with items, or \"saved\" to keep them in Read Later; ask before marking a "
        "whole page read. If a call says the token was rejected, tell the user: it has to be renewed "
        "on the server, retrying does not help."
    ),
)


def tool(fn):
    """Register fn as a tool; Feedly and fetch failures reach the model as their message, not a crash."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except (FeedlyError, FetchError) as e:
            raise ToolError(str(e)) from e
    return mcp.tool()(wrapper)


@tool
async def list_categories() -> dict:
    """The user's Feedly categories (folders) with their unread counts, and the total unread."""
    return await get_skim().categories()


@tool
async def list_unread(category: str | None = None, limit: int = 20, newer_than: str | None = None,
                      continuation: str | None = None) -> dict:
    """Unread entries, newest first, as compact rows.

    category: a category label (case-insensitive), "saved" for Read Later, a full stream id, or
    omitted for all subscriptions. limit: 1-100. newer_than: ISO date/time, only entries after it.
    continuation: from a previous result, for the next page.
    """
    return await get_skim().list_entries(category, limit=limit, newer_than=newer_than, continuation=continuation)


@tool
async def list_saved(limit: int = 20, continuation: str | None = None) -> dict:
    """The Read Later list (read and unread), newest first, as compact rows."""
    return await get_skim().list_entries("saved", limit=limit, unread_only=False, continuation=continuation)


@tool
async def get_entry(entry_id: str, fetch_original: bool | None = None, max_chars: int = 40_000) -> dict:
    """One entry's full text as markdown (title, source and link on top), plus its metadata.

    fetch_original: omitted fetches the original page only when Feedly's text is a short teaser;
    true always uses the page, false never fetches. Long articles are cut at max_chars.
    Reading does not mark the entry read.
    """
    return await get_skim().get_entry(entry_id, fetch_original=fetch_original, max_chars=max_chars)


@tool
async def mark_entries(entry_ids: list[str], mark_as: str = "read") -> dict:
    """Mark entries "read", "unread", "saved" (Read Later) or "unsaved"."""
    return await get_skim().mark(entry_ids, mark_as)


@tool
async def feedly_status() -> dict:
    """Whether the server's Feedly token works, the account it belongs to, and the rate limit."""
    return await get_skim().status()
