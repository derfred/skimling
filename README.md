# skimling

The user's Miniflux reading list as an MCP server: skim unread items in a Claude conversation, read
an article as markdown, mark things read or saved. It knows nothing about the tablet. Sending an
article there is the conversation's job: `get_entry` here, then remarkling's `push_document`.

```
list_unread ─▶ compact rows: id, title, source, date, url, 240-char summary
get_entry   ─▶ markdown: Miniflux's content, or the original page when Miniflux has a teaser
mark_entries ─▶ read / unread / saved (starred) / unsaved
```

## Tools

| Tool | What it does |
|---|---|
| `list_categories` | Categories with unread counts, plus the total |
| `list_unread(category?, limit, newer_than?, continuation?)` | Unread entries, newest first. `category` is a label, an ID, or `saved` |
| `list_saved(limit, continuation?)` | The saved (starred) entries, read and unread |
| `get_entry(entry_id, fetch_original?, max_chars)` | One article as markdown, with title, source and link on top. `text_from` says where the text came from |
| `mark_entries(entry_ids, mark_as)` | `read`, `unread`, `saved` or `unsaved` |
| `miniflux_status` | Whether the API key works, the account, and the Miniflux version |

Listing and reading never mark anything read.

"Saved" is Miniflux's star, not its "Save" button, which sends an entry to a third-party service.

## Miniflux access

`MINIFLUX_URL` is Miniflux's address without `/v1`, and `MINIFLUX_API_TOKEN` an API key from its
Settings > API Keys. Miniflux must be 2.3.2 or newer. When Miniflux rejects the key, every tool returns a
message telling the user to replace it, and `GET /status` answers 503. `GET /healthz` doesn't
call Miniflux.

`continuation` is a position in time rather than an offset, so marking a page read before
asking for the next one skips nothing.

## Original pages

When Miniflux's text for an entry is under 1,500 characters, `get_entry` fetches the article URL and
extracts the main text with trafilatura. Pass `fetch_original=false` to skip that, or `true` to
always use the page. Fetches go only to http(s) hosts that resolve to public addresses, because
the server runs inside the cluster. Each redirect hop is checked too. The check happens at
resolve time, so a host that re-resolves to a private address between the check and the connect
gets through. Egress policy is the real guard.

## HTTP

- `/mcp` serves MCP over Streamable HTTP (stateless). It has no auth of its own: anything that can
  reach it can read and mark the user's Miniflux. Put it behind the same ingress auth and
  NetworkPolicy as remarkling.
- `/healthz` is liveness. `/status` checks the Miniflux API key.

Settings (see `.env.example`): `MINIFLUX_URL`, `MINIFLUX_API_TOKEN`, `MCP_ALLOWED_HOSTS`,
`FETCH_TIMEOUT`, `FETCH_MAX_BYTES`, `LOG_FORMAT` (`text` for a terminal), `LOG_LEVEL`.

## Development

```sh
uv sync
uv run pytest
MINIFLUX_URL=... MINIFLUX_API_TOKEN=... LOG_FORMAT=text uv run skimling serve --port 8000
```

## Layout

```
skimling/
  miniflux.py    # Miniflux API v1 client: account, categories, entries, marking
  content.py     # HTML -> markdown, plain-text summaries, original-page fetch (trafilatura)
  skim.py        # what the tools do: compact rows, article markdown, marking
  mcp_server.py  # the MCP tools and instructions
  app.py         # FastAPI: /mcp, /healthz, /status; `skimling serve`
  logs.py        # JSON lines for Loki (as in remarkling)
deploy/jsonnet/  # Kubernetes objects as a jsonnet library; VERSION = the release version
scripts/release.sh
```

## Releases and deployment

This repo publishes releases and deploys nothing itself. A deployment pins a release of the
jsonnet library in `deploy/jsonnet/` and moves the pin when a new release comes out.

- **Releases.** `deploy/jsonnet/VERSION` is the release version. Release `vX.Y.Z` publishes the
  image `ghcr.io/derfred/skimling:X.Y.Z` and a GitHub release. The library at tag `vX.Y.Z`
  deploys exactly that image, and release images are never overwritten. To cut a release, run
  the **Release** workflow with a bump (`patch`, `minor` or `major`) from the GitHub app or
  website, or run `scripts/release.sh [patch|minor|major]` on `main`. Either way, the commit
  is tested first.
- **Commit images.** CI pushes `sha-<commit>` for every push, for trying a commit out.
  `.github/workflows/ghcr-cleanup.yml` deletes them weekly once they are 30 days old. Release
  images and `latest` are kept.
- **The library.** `objects(config)` renders a Deployment (one container, read-only root, port
  8000) and a ClusterIP Service on port 80. It renders no Namespace, Secret, RBAC, ingress or
  network policy: those belong to the deployment. The settings are in
  `deploy/jsonnet/config.libsonnet`:
  - `secretName`: its keys become env vars, here `MINIFLUX_API_TOKEN`. It's optional, so the
    pod starts without it.
  - `minifluxUrl`: becomes `MINIFLUX_URL`. It defaults to the in-cluster Service
    `http://miniflux.miniflux.svc.cluster.local`.
  - `env`: plain settings.
  - `host`: added to `MCP_ALLOWED_HOSTS` next to the Service's in-cluster names.
  - `resources`.

  ```jsonnet
  local skimling = import 'github.com/derfred/skimling/deploy/jsonnet/main.libsonnet';
  skimling.objects(skimling.config { namespace: 'skimling' })
  ```

## Not done yet

- Marking a whole category read (Miniflux's `PUT /v1/categories/{id}/mark-all-as-read`).
