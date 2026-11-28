import json

import httpx
import pytest

from skimling.content import FetchError, _check_public, fetch_article, plain, to_markdown
from skimling.feedly import FeedlyClient, FeedlyError, TokenRejected
from skimling.skim import Skim, row

USER = "u-123"
ALL = f"user/{USER}/category/global.all"
TECH = f"user/{USER}/category/abc-uuid"
LONG = "<p>" + "Lorem ipsum dolor sit amet. " * 80 + "</p>"


def entry(i: int, body: str = "<p>Short teaser.</p>", **extra) -> dict:
    return {"id": f"e{i}", "title": f"Post {i}", "origin": {"title": "Blog"}, "published": 1764324000000,
            "alternate": [{"href": f"https://example.com/{i}", "type": "text/html"}],
            "summary": {"content": body}, "unread": True, **extra}


class FakeFeedly:
    """A Feedly API over httpx.MockTransport; records every request."""

    def __init__(self, status: int = 200):
        self.status = status
        self.requests: list[httpx.Request] = []
        self.entries = {"e1": entry(1), "e2": entry(2, content={"content": LONG})}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="nope")
        path = request.url.path.removeprefix("/v3")
        headers = {"X-RateLimit-Count": "7", "X-RateLimit-Limit": "250", "X-RateLimit-Reset": "600"}
        if path == "/profile":
            return httpx.Response(200, json={"id": USER, "fullName": "Reader"}, headers=headers)
        if path == "/categories":
            return httpx.Response(200, json=[{"id": TECH, "label": "Tech"}])
        if path == "/markers/counts":
            return httpx.Response(200, json={"unreadcounts": [{"id": ALL, "count": 42}, {"id": TECH, "count": 5}]})
        if path == "/streams/contents":
            return httpx.Response(200, json={"items": list(self.entries.values()), "continuation": "next"})
        if path == "/entries/.mget":
            return httpx.Response(200, json=[self.entries[i] for i in json.loads(request.content) if i in self.entries])
        if path == "/markers":
            return httpx.Response(200)
        return httpx.Response(404)


def make(status: int = 200, original: str | Exception = "# Full\n\n" + "Whole article text. " * 100):
    fake = FakeFeedly(status)
    fetched: list[str] = []

    async def fetch(url: str) -> str:
        fetched.append(url)
        if isinstance(original, Exception):
            raise original
        return original

    client = FeedlyClient("tok", "https://feedly.test/v3", transport=httpx.MockTransport(fake))
    return Skim(client, fetch), fake, fetched


async def test_list_unread_resolves_category_label_and_shapes_rows():
    skim, fake, _ = make()
    out = await skim.list_entries("tech", limit=500)
    assert out["category"] == "Tech" and out["unread_in_category"] == 5 and out["continuation"] == "next"
    assert out["entries"][0] == {"id": "e1", "title": "Post 1", "source": "Blog", "published": "2025-11-28T10:00+00:00",
                                 "url": "https://example.com/1", "summary": "Short teaser.", "saved": False}
    stream = next(r for r in fake.requests if r.url.path.endswith("/streams/contents"))
    assert stream.url.params["streamId"] == TECH
    assert stream.url.params["count"] == "100"  # capped
    assert stream.url.params["unreadOnly"] == "true"
    assert stream.headers["Authorization"] == "Bearer tok"


async def test_unknown_category_lists_the_real_ones():
    skim, _, _ = make()
    with pytest.raises(FeedlyError, match="Categories: Tech"):
        await skim.list_entries("Cooking")


async def test_default_stream_is_everything_and_newer_than_is_ms():
    skim, fake, _ = make()
    await skim.list_entries(newer_than="2026-11-28T00:00:00Z")
    stream = next(r for r in fake.requests if r.url.path.endswith("/streams/contents"))
    assert stream.url.params["streamId"] == ALL
    assert stream.url.params["newerThan"] == "1795824000000"


async def test_teaser_fetches_the_original_page():
    skim, _, fetched = make()
    out = await skim.get_entry("e1")
    assert fetched == ["https://example.com/1"]
    assert out["text_from"] == "original page"
    assert out["markdown"].startswith("# Post 1\n\n*Blog · 2025-11-28T10:00+00:00*\n<https://example.com/1>")
    assert "Whole article text." in out["markdown"]


async def test_full_content_is_used_without_fetching():
    skim, _, fetched = make()
    out = await skim.get_entry("e2")
    assert fetched == [] and out["text_from"] == "feedly" and "Lorem ipsum" in out["markdown"]


async def test_failed_fetch_falls_back_to_feedly_text_with_a_note():
    skim, _, _ = make(original=FetchError("boom"))
    out = await skim.get_entry("e1")
    assert out["text_from"] == "feedly" and "boom" in out["note"] and "Short teaser." in out["markdown"]


async def test_truncates_long_articles():
    skim, _, _ = make()
    out = await skim.get_entry("e2", max_chars=500)
    assert out["truncated"] and out["markdown"].endswith("[…truncated]")


async def test_mark_sends_the_feedly_action():
    skim, fake, _ = make()
    assert await skim.mark(["e1", "e2"], "read") == {"marked": 2, "as": "read"}
    body = json.loads(fake.requests[-1].content)
    assert body == {"action": "markAsRead", "type": "entries", "entryIds": ["e1", "e2"]}
    with pytest.raises(FeedlyError):
        await skim.mark(["e1"], "archived")


async def test_rejected_token_says_how_to_renew():
    skim, _, _ = make(status=401)
    with pytest.raises(TokenRejected, match="feedly.com/v3/auth/dev"):
        await skim.categories()


async def test_status_reports_rate_limit():
    skim, _, _ = make()
    out = await skim.status()
    assert out["account"] == "Reader" and out["rate_limit"]["used"] == 7 and out["rate_limit"]["limit"] == 250


def test_row_prefers_canonical_url_and_detects_saved():
    e = entry(3, canonicalUrl="https://canon/3", tags=[{"id": f"user/{USER}/tag/global.saved"}])
    r = row(e)
    assert r["url"] == "https://canon/3" and r["saved"] is True


def test_html_helpers():
    assert to_markdown("<h2>Hi</h2><p>a <b>b</b></p><script>x()</script>") == "## Hi\n\na **b**"
    assert plain("<p>one &amp; two</p>   three", 9) == "one &…"


@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "http://10.0.0.5/", "file:///etc/passwd", "http://[::1]/"])
async def test_fetch_refuses_non_public_addresses(url):
    with pytest.raises(FetchError):
        await _check_public(url)


async def test_fetch_article_follows_redirects_and_extracts():
    page = "<html><body><article><h1>Title</h1>" + "<p>Paragraph of real article text here.</p>" * 30 + \
           "</article><footer>menu</footer></body></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, text=page, headers={"content-type": "text/html; charset=utf-8"})

    text = await fetch_article("https://site.test/old", transport=httpx.MockTransport(handler))
    assert "Paragraph of real article text here." in text
