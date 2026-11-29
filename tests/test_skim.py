import json
from datetime import datetime

import httpx
import pytest

from skimling.content import FetchError, _check_public, fetch_article, plain, to_markdown
from skimling.miniflux import MinifluxClient, MinifluxError, TokenRejected
from skimling.skim import Skim, row

LONG = "<p>" + "Lorem ipsum dolor sit amet. " * 80 + "</p>"
CATEGORIES = [{"id": 1, "title": "All", "feed_count": 1, "total_unread": 37},
              {"id": 7, "title": "Tech", "feed_count": 2, "total_unread": 5}]


def entry(i: int, body: str = "<p>Short teaser.</p>", published: str = "2025-11-28T10:00:00Z", **extra) -> dict:
    return {"id": i, "title": f"Post {i}", "feed": {"id": 3, "title": "Blog"}, "published_at": published,
            "url": f"https://example.com/{i}", "content": body, "status": "unread", "starred": False,
            "author": "", **extra}


class FakeMiniflux:
    """A Miniflux API over httpx.MockTransport; records every request."""

    def __init__(self, status: int = 200, entries: list[dict] | None = None):
        self.status = status
        self.requests: list[httpx.Request] = []
        self.entries = {e["id"]: e for e in entries or [entry(2, LONG, "2025-11-28T11:00:00Z"), entry(1)]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="nope")
        path, q = request.url.path, request.url.params
        if path == "/v1/me":
            return httpx.Response(200, json={"id": 1, "username": "reader"})
        if path == "/v1/version":
            return httpx.Response(200, json={"version": "2.3.5"})
        if path == "/v1/categories":
            return httpx.Response(200, json=CATEGORIES)
        if path == "/v1/entries" and request.method == "PUT":
            body = json.loads(request.content)
            for i in body.pop("entry_ids"):
                self.entries[i].update(body)
            return httpx.Response(204)
        if path == "/v1/entries":
            def at(e):
                return datetime.fromisoformat(e["published_at"]).timestamp()
            found = [e for e in self.entries.values()
                     if ("status" not in q or e["status"] == q["status"])
                     and ("starred" not in q or e["starred"])
                     and ("published_before" not in q or at(e) < int(q["published_before"]))
                     and ("published_after" not in q or at(e) > int(q["published_after"]))]
            found.sort(key=at, reverse=True)
            return httpx.Response(200, json={"total": len(found), "entries": found[:int(q["limit"])]})
        e = self.entries.get(int(path.rsplit("/", 1)[1])) if path.startswith("/v1/entries/") else None
        return httpx.Response(200, json=e) if e else httpx.Response(404, json={"error_message": "resource not found"})


def make(status: int = 200, original: str | Exception = "# Full\n\n" + "Whole article text. " * 100,
         entries: list[dict] | None = None):
    fake = FakeMiniflux(status, entries)
    fetched: list[str] = []

    async def fetch(url: str) -> str:
        fetched.append(url)
        if isinstance(original, Exception):
            raise original
        return original

    client = MinifluxClient("tok", "https://miniflux.test", transport=httpx.MockTransport(fake))
    return Skim(client, fetch), fake, fetched


def listing(fake: FakeMiniflux) -> httpx.Request:
    return next(r for r in fake.requests if r.url.path == "/v1/entries")


async def test_list_unread_resolves_category_label_and_shapes_rows():
    skim, fake, _ = make()
    out = await skim.list_entries("tech", limit=500)
    assert out["category"] == "Tech" and out["unread_in_category"] == 2 and out["continuation"] is None
    assert out["entries"][1] == {"id": 1, "title": "Post 1", "source": "Blog", "published": "2025-11-28T10:00+00:00",
                                 "url": "https://example.com/1", "summary": "Short teaser.", "saved": False}
    params = listing(fake).url.params
    assert params["category_id"] == "7" and params["status"] == "unread"
    assert params["limit"] == "100"  # capped
    assert listing(fake).headers["X-Auth-Token"] == "tok"


@pytest.mark.parametrize("category, id_, starred", [
    (None, None, None), ("7", "7", None), ("saved", None, "true"),
    ("All", "1", None),  # a category of that title, Miniflux's default one, not everything
])
async def test_category_filters(category, id_, starred):
    skim, fake, _ = make()
    await skim.list_entries(category)
    params = listing(fake).url.params
    assert params.get("category_id") == id_ and params.get("starred") == starred


async def test_unknown_category_lists_the_real_ones():
    skim, _, _ = make()
    with pytest.raises(MinifluxError, match="Categories: All, Tech"):
        await skim.list_entries("Cooking")


async def test_categories_have_unread_counts():
    skim, _, _ = make()
    out = await skim.categories()
    assert out["unread_total"] == 42
    assert out["categories"][1] == {"label": "Tech", "id": 7, "unread": 5}


async def test_newer_than_is_epoch_seconds_and_the_count_ignores_it():
    skim, fake, _ = make()
    out = await skim.list_entries(newer_than="2025-11-28T10:30:00Z")
    assert [e["id"] for e in out["entries"]] == [2] and out["unread_in_category"] == 2
    assert listing(fake).url.params["published_after"] == "1764325800"


async def test_bad_dates_and_continuations_are_reported():
    skim, _, _ = make()
    with pytest.raises(MinifluxError, match="ISO"):
        await skim.list_entries(newer_than="yesterday")
    with pytest.raises(MinifluxError, match="continuation"):
        await skim.list_entries(continuation="next")


@pytest.mark.parametrize("mark", [False, True])
async def test_paging_shows_every_entry_once(mark):
    # Several entries per second, with different fractions, and more in one second than fit a page.
    times = ["10:00:03Z"] + [f"10:00:02.{i}00Z" for i in range(7)] + ["10:00:01Z", "10:00:01Z", "10:00:00Z"]
    skim, _, _ = make(entries=[entry(i + 1, published=f"2025-11-28T{t}") for i, t in enumerate(times)])
    shown: list[int] = []
    continuation = None
    while True:
        out = await skim.list_entries(limit=3, continuation=continuation)
        ids = [e["id"] for e in out["entries"]]
        assert ids
        shown += ids
        if mark:
            await skim.mark(ids, "read")
        continuation = out["continuation"]
        if continuation is None:
            break
    assert sorted(shown) == list(range(1, len(times) + 1))


async def test_list_saved_includes_read_entries():
    skim, _, _ = make(entries=[entry(1, starred=True, status="read"), entry(2)])
    out = await skim.list_saved()
    assert [e["id"] for e in out["entries"]] == [1] and out["entries"][0]["saved"] is True


async def test_teaser_fetches_the_original_page():
    skim, _, fetched = make()
    out = await skim.get_entry(1)
    assert fetched == ["https://example.com/1"]
    assert out["text_from"] == "original page" and out["unread"] is True
    assert out["markdown"].startswith("# Post 1\n\n*Blog · 2025-11-28T10:00+00:00*\n<https://example.com/1>")
    assert "Whole article text." in out["markdown"]


async def test_full_content_is_used_without_fetching():
    skim, _, fetched = make()
    out = await skim.get_entry(2)
    assert fetched == [] and out["text_from"] == "miniflux" and "Lorem ipsum" in out["markdown"]


async def test_failed_fetch_falls_back_to_miniflux_text_with_a_note():
    skim, _, _ = make(original=FetchError("boom"))
    out = await skim.get_entry(1)
    assert out["text_from"] == "miniflux" and "boom" in out["note"] and "Short teaser." in out["markdown"]


async def test_unknown_entry():
    skim, _, _ = make()
    with pytest.raises(MinifluxError, match="No Miniflux entry 99"):
        await skim.get_entry(99)


async def test_truncates_long_articles():
    skim, _, _ = make()
    out = await skim.get_entry(2, max_chars=500)
    assert out["truncated"] and out["markdown"].endswith("[…truncated]")


@pytest.mark.parametrize("as_, change", [
    ("read", {"status": "read"}), ("unread", {"status": "unread"}),
    ("saved", {"starred": True}), ("unsaved", {"starred": False}),
])
async def test_mark_sends_the_change(as_, change):
    skim, fake, _ = make()
    assert await skim.mark([1, 2], as_) == {"marked": 2, "as": as_}
    assert json.loads(fake.requests[-1].content) == {"entry_ids": [1, 2], **change}


async def test_mark_refuses_other_values():
    skim, _, _ = make()
    with pytest.raises(MinifluxError):
        await skim.mark([1], "archived")


async def test_rejected_key_says_how_to_replace_it():
    skim, _, _ = make(status=401)
    with pytest.raises(TokenRejected, match="Settings > API Keys"):
        await skim.categories()


@pytest.mark.parametrize("response", [httpx.Response(200, text="<html>Log in</html>"),
                                      httpx.Response(302, headers={"location": "/login"})])
async def test_a_login_page_is_an_error_not_a_crash(response):
    client = MinifluxClient("tok", "https://miniflux.test", transport=httpx.MockTransport(lambda _: response))
    with pytest.raises(MinifluxError):
        await client.me()


async def test_status_reports_account_and_version():
    skim, _, _ = make()
    assert await skim.status() == {"ok": True, "account": "reader", "miniflux_version": "2.3.5"}


def test_row_normalises_to_utc():
    assert row(entry(3, published="2025-11-28T11:00:00.123456+01:00"))["published"] == "2025-11-28T10:00+00:00"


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
