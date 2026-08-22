# kb — federated document intelligence

Connect to any storage provider, maintain a durable source-independent identity
for every document, and enrich them with local AI — without ever touching the
originals.

- [VISION.md](VISION.md) — what we are building and why. **The core product is
  not RAG**; it is a durable file-intelligence indexer. Vector search,
  PageIndex, and chat are add-ons that plug into it.
- [docs/architecture.md](docs/architecture.md) — how the pieces fit, what each
  component is deliberately not allowed to know, and the contracts between them.
- [docs/playbook.md](docs/playbook.md) — the features that decide success and
  the reusable learnings behind them, distilled from the research below.
- [docs/research/](docs/research/) — verified provider API findings and the
  adversarial competitive survey that shaped the design.

## Status — M1 core, working

The founding rule holds end to end:

> A file's identity must be independent of its current path, filename, or provider.

Verified at both capability extremes (14 tests, `pytest`):

| Exit criterion | Behaviour |
|---|---|
| upload | indexed, processors run |
| rename | same `document_id`, zero reprocessing, artifacts retained |
| move | same `document_id`, location history appended |
| edit | new version, processors re-run |
| delete | tombstone; history and intelligence retained |
| restore | same `document_id` reactivated, history intact |
| duplicate | processing reused (including across providers) |
| folder rename | entire subtree rebased; providers emit no descendant entries |
| folder delete | cascade to every descendant, each tombstoned |

## Layout

```
src/kb/
  events.py              unified vocabulary: capabilities, observations, canonical events
  connectors/
    base.py              the six-method connector contract
    local_folder.py      tier 3 capability floor (no ids, no feed, no free hash)
  identity.py            the identity engine — raw observations -> canonical events
  registry/
    models.py            documents / locations / versions / content_objects / artifacts
                         / folders / connector state / event log
    store.py             registry data access
  processing.py          processor plugin DAG, cached by content hash
  credentials.py         credential references — pointers, never secrets
  sync.py                orchestrator — the only place the layers meet
  api/                   HTTP surface: configuration + tracking; app.py, web.py
  cli.py
web/                     the UI — a separate Vite + Svelte app, HTTP only
```

Three deliverables, in dependency order: **core** (`src/kb/` minus `api/`),
**api** (`src/kb/api/`), **web** (`web/`). The web app reaches the platform only
over `/api`, so it holds no privilege a script does not. The backend serves the
built bundle as a convenience and never imports from it — the API is fully
functional with no UI built at all.

Components may import only from the layers below them; the rule is enforced by
[tests/test_layering.py](tests/test_layering.py) rather than by convention. Most
importantly, **connectors cannot see the registry** — a connector that could
would start resolving identity, and every new provider would cost a project
instead of a weekend.

## Try it

```bash
make install
make test
```

Then start both halves with one command — API on :8000, UI on :5173, and one
Ctrl-C stops both:

```bash
make dev
```

`make` with no target lists everything. Ports and database are overridable:
`API_PORT=8080 DB=/tmp/kb.db make dev`.

## Configure it

```bash
cp .env.example .env && chmod 600 .env
```

Loaded at startup by `kb` and by the API — before anything reads the
environment, which includes every `env:` credential reference a source holds.
Precedence is the one you would guess, and it is tested:

```
--db flag  >  exported variable  >  .env  >  built-in default
```

So `KB_API_TOKEN=other kb serve` still does what it looks like it does with a
`.env` sitting next to it. Nothing else in the codebase reads the file:
components keep taking configuration from `os.environ`, so there is one
mechanism to reason about and importing `kb` as a library reads no files.

The startup line names the keys it loaded and never their values.
`.env` holds real credentials by design, so its permissions are checked and a
group- or world-readable file is called out.

The web app reads none of this. It has no build-time configuration at all — only
relative `/api` URLs — which is what lets one bundle be served from any origin.

Configure a source, then scan it:

```bash
kb source keys webdav
export KB_NEXTCLOUD_APP_PASSWORD='...'
kb source add nextcloud --kind webdav \
  --set base_url=https://cloud.example.com/remote.php/dav/files/alice \
  --set username=alice \
  --set password_ref=env:KB_NEXTCLOUD_APP_PASSWORD
kb scan nextcloud
kb ls
kb show <document-id-prefix>
```

Or a local tree:

```bash
kb source add docs --kind local_folder --set root=~/Documents
kb scan docs
```

Rename, move, or edit files and scan again — identity survives.

A first scan is interruptible. Hashing — the part that reads bytes — commits one
file at a time, identity commits atomically, and processing is driven by what is
missing rather than by what changed. So a scan killed at 90% keeps every
download it made, and the next pass finishes the remaining 10% instead of
starting over. Nothing re-reads a file whose etag has not moved.

Secrets are never stored. `kb source add` **refuses** a literal password and
tells you to pass a reference (`env:` or `file:`) instead, so the value stays
out of the database and out of every backup of it.

## Inspect it

Populate a database with a realistic history — a rename, a move, an edit, a
duplicate, a tombstone — and look at it:

```bash
make demo
make dev
```

`make dev` runs the two halves as separate processes: uvicorn reloading on
Python changes, and Vite on :5173 proxying `/api` back to it. Either half can
restart without the other, which is the point of the split — if the UI ever
needs something the API does not expose, that surfaces immediately as a missing
endpoint.

For the production shape instead — one process, built assets, no Node running:

```bash
make serve
```

Nothing breaks if the UI was never built: `/` then serves the build
instructions and the API works as normal. Point `KB_WEB_DIST` at a bundle to
serve one from elsewhere.

On http://127.0.0.1:8420, an inspector answering two questions: what is configured, and what is being
tracked. Sources say in plain language what each sync will cost and how identity
is resolved, which credentials they reference and whether those resolve, and
their cursor state — and can be added, tested, scanned and removed from the UI.
The register lists every document with its version, path, and artifact counts;
opening one shows its whole life — every path it has held, every content
version, and the derived intelligence, all hanging off one `document_id`.

Secrets are never shown. Source config holds *references*
(`client_secret_ref: "env:KB_..."`); the inspector reports whether each resolves
and flags any secret stored inline as a misconfiguration.

Set `KB_API_TOKEN` to require a bearer token. Binding to anything other than
localhost without it is refused — the inspector serves summaries and extracted
text, which are as sensitive as the documents themselves.

## Providers

| Connector | Identity | Sync | Notes |
|---|---|---|---|
| `local_folder` | content hash | full scan | the capability floor, kept for tests |
| `webdav` | `oc:fileid` on Nextcloud/ownCloud, else content hash | full scan | ETag avoids re-reading unchanged files |
| `dropbox` | planned | delta + webhooks | research in `docs/research/dropbox.md` |
| `sharepoint` | planned | Graph delta | research in `docs/research/sharepoint.md` |

## Adding a provider

Implement six methods and declare capabilities:

```python
class MyConnector:
    kind = "myprovider"

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(stable_object_id=True, change_feed=True,
                            hash_without_download=True, permissions=True)

    def list_changes(self, cursor): ...
    def get_object(self, object_id): ...
    def get_content(self, object_id): ...
    def get_metadata(self, object_id): ...
    def get_permissions(self, object_id): ...
    def resolve_path(self, object_id): ...
```

Nothing downstream is provider-aware. The declared capabilities pick the
identity engine's resolution strategy: lookup when stable ids exist, hash-based
pairing when they do not.

## Next

- Vector store and PageIndex plugins (they appear in the pipeline view on
  registration)
- Dropbox connector (delta feed + webhooks; the primary corpus)
- SharePoint / Graph connector
- Real extraction (Docling, Tika, OCR) and LLM enrichment behind the existing
  processor interface
- Postgres + FTS + pgvector; two-level retrieval; MCP surface over the same
  service layer
