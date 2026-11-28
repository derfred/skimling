# skimling

The user's Feedly reading list as an MCP server: skim unread items in a Claude conversation, read
an article as markdown, mark things read or saved. It knows nothing about the tablet. Sending an
article there is the conversation's job: `get_entry` here, then remarkling's `push_document`.

```
list_unread ─▶ compact rows: id, title, source, date, url, 240-char summary
get_entry   ─▶ markdown: Feedly's full content, or the original page when Feedly has a teaser
mark_entries ─▶ read / unread / saved (Read Later) / unsaved
```

## Tools

| Tool | What it does |
|---|---|
| `list_categories` | Categories (folders) with unread counts, plus the total |
| `list_unread(category?, limit, newer_than?, continuation?)` | Unread entries, newest first. `category` is a label, `saved`, or a stream ID |
| `list_saved(limit, continuation?)` | The Read Later list |
| `get_entry(entry_id, fetch_original?, max_chars)` | One article as markdown, with title, source and link on top. `text_from` says where the text came from |
| `mark_entries(entry_ids, mark_as)` | `read`, `unread`, `saved` or `unsaved` |
| `feedly_status` | Whether the token works, the account, and the rate limit |

Listing and reading never mark anything read.

## Feedly access

A developer access token from <https://feedly.com/v3/auth/dev> goes in `FEEDLY_ACCESS_TOKEN`.
These tokens expire. When Feedly rejects the token, every tool returns a message telling the user
to renew it, and `GET /status` answers 503. `GET /healthz` doesn't call Feedly.

Calls count against Feedly's rate limit. `list_unread` makes two to four calls: the profile on
first use, the categories when given a label, the stream, and the unread counts. `get_entry` makes one call.

## Original pages

When Feedly's text for an entry is under 1,500 characters, `get_entry` fetches the article URL and
extracts the main text with trafilatura. Pass `fetch_original=false` to skip that, or `true` to
always use the page. Fetches go only to http(s) hosts that resolve to public addresses, because
the server runs inside the cluster. Each redirect hop is checked too. The check happens at
resolve time, so a host that re-resolves to a private address between the check and the connect
gets through. Egress policy is the real guard.

## HTTP

- `/mcp` serves MCP over Streamable HTTP (stateless). It has no auth of its own: anything that can
  reach it can read and mark the user's Feedly. Put it behind the same ingress auth and
  NetworkPolicy as remarkling.
- `/healthz` is liveness. `/status` checks the Feedly token.

Settings (see `.env.example`): `FEEDLY_ACCESS_TOKEN`, `FEEDLY_API_URL`, `MCP_ALLOWED_HOSTS`,
`FETCH_TIMEOUT`, `FETCH_MAX_BYTES`, `LOG_FORMAT` (`text` for a terminal), `LOG_LEVEL`.

## Development

```sh
uv sync
uv run pytest
FEEDLY_ACCESS_TOKEN=... LOG_FORMAT=text uv run skimling serve --port 8000
```

## Layout

```
skimling/
  feedly.py      # Feedly Cloud API v3 client: profile, categories, counts, streams, entries, markers
  content.py     # HTML -> markdown, plain-text summaries, original-page fetch (trafilatura)
  skim.py        # what the tools do: compact rows, article markdown, marking
  mcp_server.py  # the MCP tools and instructions
  app.py         # FastAPI: /mcp, /healthz, /status; `skimling serve`
  logs.py        # JSON lines for Loki (as in remarkling)
```

## Not done yet

- Deployment: a jsonnet library under `deploy/` like remarkling's, and the app in
  bugzoo-infrastructure (namespace, Secret for the token, ingress, egress to cloud.feedly.com and
  to article sites).
- A release workflow (X.Y.Z images). CI pushes `sha-<commit>` images only.
- Marking a whole category read up to an entry (Feedly's `lastReadEntryId`).
