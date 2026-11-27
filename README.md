# kb — file intelligence for self-hosted apps

kb reads your files so your apps don't have to. It watches the storage you
already run (Nextcloud now, OpenCloud next) over WebDAV, keeps a durable
identity for every file through renames, moves and edits, and produces the
facts inside them — text, pages, summaries, entities, dates, app-specific
extractions, search — once, with provenance, for any app that asks.

Storage keeps the files. kb keeps the facts. Apps (MedVault, and an
identity/education/career app next) own meaning, rules and corrections.

- [VISION.md](VISION.md) — what kb is, what it is not, and why.
- [docs/core-design.md](docs/core-design.md) — how apps consume kb: extraction
  profiles, runs, events, the data model, the MedVault migration, open
  questions and the first milestone. **Start here for what is next.**
- [docs/architecture.md](docs/architecture.md) — how today's code fits together
  and the layering rule that keeps it honest.
- [docs/runtime.md](docs/runtime.md) — how today's code runs.
- [docs/playbook.md](docs/playbook.md) — engineering lessons and provider traps.

## Status

**Built and tested — the identity foundation.** A file's identity is
independent of its path, name and provider (14 tests, `pytest`):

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

**Built — the app contract, slice 1** ([core-design §5](docs/core-design.md)):
scoped app tokens (`kb app add medvault --grant nextcloud:/Medical`),
`/v1/sources`, `/v1/documents`, `/v1/changes` and originals streamed through
kb, so apps never touch storage. Storage credentials are encrypted at rest with
the key kept outside the data directory. No code path writes to storage, which
is enforced by a test.

**Built — profiles and results, slice 2:** apps register an extraction
profile (JSON Schema + prompt + model); kb runs Claude, a local Ollama model,
or a free `mock`, once per file content, and reports results through
`/v1/changes`. Changing a profile marks old results stale; nothing re-runs
until the app asks for a backfill.

**Not built yet:** the shared content layer (text, pages, summaries,
entities), search, MCP, and purging results 30 days after a delete.
Storage is SQLite.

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

Read from the working directory only (or from `KB_ENV_FILE`) — kb never searches parent folders, so it can't pick up another project's secrets. Loaded at startup by `kb` and by the API — before anything reads the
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

## Run kb for an app

Apps read from kb, never from storage. To run kb locally for MedVault against
its dev WebDAV (rclone on `http://localhost:58080`, user `dev`/`dev`):

```bash
export KB_DEV_WEBDAV_PASSWORD=dev
kb source add devdav --kind webdav \
  --set base_url=http://localhost:58080 --set username=dev \
  --set password_ref=env:KB_DEV_WEBDAV_PASSWORD \
  --set root_path=/Medical --set flavor=generic --set refresh_seconds=60
kb scan devdav
kb app add medvault --grant devdav:/Medical      # prints the token once
kb up                                            # API on :8000, rescans on schedule
```

```bash
curl -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8000/v1/folders?path=/Medical'
```

`flavor=generic` because rclone has no stable file ids; identity then pairs by
content hash. Against real Nextcloud use `flavor=nextcloud` and an app
password. The contract is [docs/core-design.md §5](docs/core-design.md); the
OpenAPI spec is at `/api/openapi.json`.

## Run it in Docker

The root `Dockerfile` builds one image running `kb up`: API and UI, workers and
scheduler, on port 8000. State goes in two volumes, kept apart so a copy of the
data cannot decrypt the storage passwords in it:

| Mount | Holds |
| --- | --- |
| `/data` | `kb.db` and the encrypted secret store |
| `/secrets` | `kb.key`, created at first start (or set `KB_SECRET_KEY` and skip this mount) |

```bash
docker build -t kb .
```

```bash
docker run -p 8000:8000 -e KB_API_TOKEN=... -v kb-data:/data -v kb-secrets:/secrets kb
```

It refuses to start without `KB_API_TOKEN`. `GET /api/health` needs no token
and backs the image's `HEALTHCHECK`. Back up `/secrets` somewhere other than
where `/data` goes: lose the key and every stored password must be entered
again.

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

Slice 3 ([core-design §11](docs/core-design.md)): the shared layer — text
layer, page images, classification, summaries, entities, dates — then
Postgres, embeddings and search, and kb's MCP server.
