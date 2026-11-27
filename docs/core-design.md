# kb as the shared file-intelligence core — design

Status: **agreed direction, being built**, November 2026. Decisions marked ✅
were agreed with the user; §10 lists what is still open. The *why* is in
[VISION.md](../VISION.md); this document is the *how*, and the API in §5 is
the contract MedVault integrates against.

---

## 1. Decisions

| | Decision |
|---|---|
| ✅ | **Storage owns the files.** Users place and organise files in Nextcloud/OpenCloud themselves. Nothing — kb or any app — ever moves, renames, deletes or writes a file. **Read-only everywhere.** |
| ✅ | **kb stands on its own.** It has its own UI, where the user adds storage credentials and chooses which paths to watch and extract from. kb is useful with no app at all. |
| ✅ | **Apps depend on kb and never talk to storage.** An app consumes kb's documents and extractions and presents them in an organised, domain-specific way. Even "show the original" streams through kb. **Only kb holds storage credentials.** |
| ✅ | **Credentials are stored encrypted, with the key outside the database.** Nothing writes, but Nextcloud app passwords cannot be made read-only, so a leaked credential could. |
| ✅ | **Apps get a kb token scoped to sources and paths** (for example: the `nextcloud` source, under `/Medical`). kb answers every call, search included, only from inside those grants. |
| ✅ | **Folder layout is a hint apps may use.** `Medical/Ammi/` means Ammi. The app decides what a folder means; kb reports paths and their history. |
| ✅ | **Two MCP layers.** kb exposes MCP for raw content (documents, text, pages, search). Each app exposes MCP for its organised domain data (MedVault: people, medications, labs — each linked back to a kb document). |
| ✅ | **The line:** if the AI has to open the file, it is a kb job (a profile). Apps may use their own LLMs over kb's results, never over file bytes. |
| ✅ | **kb does its own content extraction.** Storage-side extraction (OpenCloud Tika, Nextcloud full-text search) is not consumable by apps in a usable form. |
| ✅ | **Identity tracking exists so AI is paid once per content**, and so apps hold a reference that survives moves. Deleted files' results are kept 30 days. |
| ✅ | **Apps register extraction profiles** (JSON Schema + prompt + model + scope); kb versions them by hash. |
| ✅ | **A changed profile applies to new files only.** Existing files show as *stale*; they are re-run when the app (or the user) asks for a backfill. Changing the model is a profile change. |
| ✅ | **Cost is saved in kb, invisibly.** An app treats every document as its own and asks for its result. kb answers from any earlier run on the same content. |
| ✅ | **Grouping files into records, and corrections, belong to the app.** |
| ✅ | **kb in Python, apps in TypeScript**, over HTTP with an OpenAPI-generated client. |

Superseded during discussion, recorded so nobody re-derives them: apps filing
files via WebDAV; apps holding their own WebDAV credentials; apps registering a
storage source per account. All replaced by the read-only, kb-holds-credentials
model above.

---

## 2. Where we start from

### What kb already has (and keeps)

- **Durable identity** — a `document_id` that survives rename, move, edit,
  delete/restore and duplicates, with append-only location history and content
  versions. On Nextcloud it keys on `oc:fileid`; elsewhere it pairs by content
  hash. ([architecture.md §4.3](architecture.md))
- **A WebDAV connector** that recognises Nextcloud and OpenCloud and uses ETags
  so a rescan downloads nothing that has not changed.
- **Resumable scans**, deletion guards, a SQLite-backed job queue, `kb up`.
- **An inspector UI** where sources are added, probed and scanned, with
  credentials kept in a 0600 secret file outside the database.
- **A processor DAG** cached by content hash — with stub processors only.

### Why it felt "not very useful"

| Gap | Consequence |
|---|---|
| processors were stubs | identity was tracked perfectly and nothing was learned from it |
| no concept of an app | no way for MedVault to say what it wants, or to hear back |
| "local AI only" as a rule | MedVault's default (Claude) was ruled out |
| derived results treated as disposable | fine for text extraction, wrong for paid, non-deterministic LLM runs |
| no home for human-asserted facts | a correction would be overwritten by the next run |
| events logged but never delivered | consumers would have had to poll tables |

### What MedVault built that moves into kb

MedVault's ingest polled an Inbox, downloaded, hashed, deduped, called Claude,
moved the file and wrote domain rows, all in one function. Under this design
the polling, downloading, hashing, deduping and AI call are kb's; MedVault
keeps the domain rows, the people, the UI and the corrections — and the moving
disappears, because nothing writes.

---

## 3. Responsibilities

| Concern | Storage | kb | App |
|---|---|---|---|
| Files, folders, organisation | ✓ (the user arranges them) | — | — |
| Storage credentials | — | ✓ encrypted, key outside the DB | never |
| Which paths are watched | — | ✓ set in kb's UI | — |
| Change detection, identity, versions, history | — | ✓ | holds `document_id` |
| Streaming originals | — | ✓ | asks kb |
| Text / OCR / pages / summaries / entities / dates | — | ✓ shared layer | — |
| Embeddings and search | — | ✓ | queries kb |
| Domain extraction | — | runs the profile | owns schema and prompt |
| Dedup of AI work | — | ✓ invisibly, by content | never thinks about it |
| What a folder means (`Ammi/` = Ammi) | — | reports paths | ✓ |
| Grouping files into records | — | exposes paths and facts | ✓ |
| Cross-file conclusions | — | — | ✓ (may use its own LLM, over kb facts) |
| Corrections, verified values | — | — | ✓ |
| End-user UI and login | — | operator UI | ✓ domain UI |
| MCP | — | raw content | domain data |
| App ↔ kb access | — | issues tokens with grants | holds its token |

---

## 4. Data model (kb)

Existing tables carry over unchanged in meaning: `sources`, `documents`,
`document_locations`, `document_versions`, `content_objects`, `source_folders`,
`connector_state`, `hash_ledger`, `document_events`. SQLite today; Postgres
when search and multiple workers need it (§11).

New or changed:

```
sources              config.root_path stays: the subtree kb watches. Several
                     watched paths on one account = several sources for now (§10).

apps                 id, name, token_hash, token_prefix, created_at, revoked_at
app_grants           app_id, source_id, path_prefix          -- what an app may read

content_objects      + unreferenced_since    -- set when no live document points at it;
                                             -- results purged 30 days later

artifacts            (was derived_artifacts) -- the shared layer
  content_hash, kind                         -- text | pages | toc | summary |
                                             -- classification | entities | dates
  producer, producer_version, config_hash,
  inputs_hash                                -- hash of the upstream artifacts read
  data, created_at

chunks               content_hash, chunk_no, page_from, page_to, text,
                     embedding, embedding_model                  -- search (Postgres)

profiles             id, app_id, name, scope                     -- "medvault-claude"; scope is
                                                                 -- editable, outside the hash
profile_versions     id, profile_id, definition_hash, schema, prompt, model,
                     inputs, created_at, is_current

extraction_runs      id, profile_version_id, content_hash,
                     document_id, version_id                     -- what it ran for first
                     provider, model_requested, model_used,      -- fallback can differ
                     tokens_in, tokens_out, status, error,
                     output,                                     -- validated against schema
                     trigger,                                    -- new_file | backfill | manual
                     started_at, finished_at
```

Credentials live in the secret store, not a table: an encrypted file whose key
comes from `KB_SECRET_KEY` or a key file, never from the database or the data
directory.

**What counts as owing a run** (gap-driven, as kb's processing is today):

- *pending* — a document in the profile's scope whose content has **no run
  under any version** of the profile → run it.
- *stale* — its content has runs only under **older** versions → do not run;
  count it; run on backfill.
- *current* — a successful run under the current version exists.

**Dedup.** Results hang off content, not documents. Two documents with the same
bytes — the same report in two family members' folders, or a re-upload — share
one run. The app sees two documents and asks for each result; both answers come
from one AI call.

---

## 5. App API — `/v1`

The contract apps code against. OpenAPI-described; MedVault uses a generated
TypeScript client. The operator UI keeps its own `/api` routes.

### 5.1 Auth

```
Authorization: Bearer kbapp_<prefix>_<secret>
```

- Tokens are created in kb (UI or `kb app add medvault --grant nextcloud:/Medical`)
  and shown once. kb stores only a hash.
- A token carries **grants**: `(source_id, path_prefix)` pairs. Every `/v1`
  response is filtered to documents whose current path is inside a grant.
- A document outside every grant is `404`, not `403` — an app cannot probe for
  files it may not see.

### 5.2 Sources

```
GET /v1/sources
→ { "sources": [ { "source_id": "nextcloud", "name": "Nextcloud",
                    "kind": "webdav", "grants": ["/Medical"] } ] }
```

### 5.3 Documents

```
GET /v1/documents?source_id=nextcloud&path_prefix=/Medical/Ammi
                 &include_deleted=false&limit=200&cursor=<opaque>
→ {
    "documents": [ {
      "document_id": "1f0c…",        // durable: survives rename, move, edit
      "source_id":   "nextcloud",
      "path":        "/Medical/Ammi/2026/lab-march.pdf",
      "name":        "lab-march.pdf",
      "status":      "active",        // active | deleted
      "content_hash":"sha256:9b2e…",
      "mime_type":   "application/pdf",
      "size":        482113,
      "version_id":  "7d41…",
      "version":     2,               // increments only when the bytes change
      "modified_at": "2026-03-14T09:12:00Z",
      "deleted_at":  null
    } ],
    "next_cursor": null
  }

GET /v1/documents/{document_id}
→ the same object, plus
    "locations": [ { "path", "valid_from", "valid_to" } ],   // every path it has held
    "versions":  [ { "version_id", "version", "content_hash", "size", "created_at" } ]
```

### 5.3a Folders — one level at a time, for pickers

```
GET /v1/folders?source_id=nextcloud&path=/Medical
→ {
    "source_id": "nextcloud",
    "path": "/Medical",
    "parent": null,                 // null when the parent is outside the grants
    "document_count": 5,            // active documents anywhere below
    "folders": [ { "name": "Ammi", "path": "/Medical/Ammi", "document_count": 4 },
                 { "name": "Nani", "path": "/Medical/Nani", "document_count": 0 } ]
  }
```

- Without `path`, lists the token's grant roots on the source.
- `source_id` may be omitted when the token reads one source.
- Empty folders appear when the provider reports directories (WebDAV does).
  Folders are also inferred from document paths, for providers that do not.
- A path outside the grants is 404.

### 5.4 Changes since a cursor

```
GET /v1/changes?after=0&limit=500[&source_id=nextcloud]
→ {
    "changes": [ {
      "seq": 1042,
      "type": "created",       // created | changed | renamed | moved | deleted | restored
                               // | result.ready | result.failed   (§5.6)
      "document_id": "1f0c…",
      "source_id": "nextcloud",
      "path": "/Medical/Ammi/2026/lab-march.pdf",
      "previous_path": null,   // set on renamed / moved
      "version_id": "7d41…",
      "content_hash": "sha256:9b2e…",
      "occurred_at": "2026-11-26T10:02:11Z"
    } ],
    "next": 1042,              // pass as ?after= next time
    "has_more": false
  }
```

- **Which fields are set, by type** (anything not listed is `null`; for the
  full current state call `GET /v1/documents/{id}`):

  | type | path | previous_path | version_id | content_hash |
  |---|---|---|---|---|
  | created, changed | ✓ | — | ✓ | ✓ |
  | renamed, moved | ✓ | ✓ | — | — |
  | deleted | — | ✓ | — | — |
  | restored | ✓ | — | — | usually |
  | result.ready, result.failed | ✓ | — | ✓ | ✓ |

  A rename or move never changes the bytes, so it carries no hash or version.
  A document that moves *into* a grant arrives as `moved`; fetch it to learn
  its hash and version.
- `after=0` replays everything inside the grants; an app can rebuild from it.
- A change is visible if its `path` **or** `previous_path` is inside a grant.
  A `moved` whose new path is outside every grant means the document **left
  the app's scope**; treat it like `deleted`.
- `Unchanged` and `DuplicateLinked` are internal and not emitted.
- Poll is the contract. A webhook nudge (`POST {notify_url} {"after": seq}`)
  comes later and only ever says "poll now".

### 5.5 Originals

```
GET /v1/documents/{document_id}/content
→ 200, streamed bytes
  Content-Type: <mime_type>
  Content-Disposition: inline; filename="<name>"
  ETag: "<content_hash of what kb last recorded>"
  410 if the document is deleted; 502 if the storage server is unreachable
```

kb fetches from storage at request time with its own credential; nothing is
cached. Storage keeps only the current bytes, so only the current version can
be streamed.

### 5.6 Profiles and results

```
PUT /v1/profiles/medvault.medical
{
  "schema": { …JSON Schema… },            // z.toJSONSchema(extractionSchema)
  "prompt": { "system": "…", "user": "…" },
  "model":  { "provider": "anthropic", "name": "claude-…", "effort": "medium" },
  "inputs": ["pdf", "images"],            // what the model is shown
  "scope":  [ { "source_id": "nextcloud", "path_prefix": "/Medical/Ammi" } ]  // ⊆ grants
}
→ { "name": "medvault.medical", "version": "a91f03c2",   // definition hash
    "changed": true,
    "counts": { "current": 0, "stale": 212, "pending": 3, "failed": 0 } }
```

- Idempotent: an unchanged definition returns `changed: false`. Call it on every
  app start.
- Anything in the definition changing — schema, prompt, **model**, inputs —
  makes a new version. New documents get it; existing ones become *stale*.
- **`scope` absent** defaults to all the app's grants. **`scope: []` means no
  documents** — never "everything". Apps that manage scope per person should
  always send the field.
- **Identical definitions share work across profiles.** One profile per
  person with the same schema, prompt and model is fine: the same file in two
  people's folders is read once. The second profile gets its own run, copied
  from the first — `trigger: "shared"`, the same `output` and `model_used`,
  `tokens` null because nothing was spent.
- **Scope is not part of the definition.** Re-PUT with a different scope and
  the version is unchanged; nothing goes stale. A document that *enters* the
  scope with no run under any version of this profile becomes *pending* and
  runs; one that *leaves* keeps its results, and its result status reads
  `out_of_scope`.
- **Choosing a model per person** is several profiles with disjoint scopes —
  e.g. `medvault-claude` scoped to the folders of people who use Claude,
  `medvault-ollama` to those who chose local. Moving a person's folder from
  one scope to the other makes their documents pending under the other
  profile, so they are re-read by the model they chose. Overlapping scopes run
  both profiles; keeping them disjoint is the app's job.

```
GET  /v1/profiles/medvault.medical            → definition + version + counts
POST /v1/profiles/medvault.medical/backfill   { "path_prefix"?: "/Medical/Ammi" }
                                              → { "queued": 212 }

GET  /v1/documents/{document_id}/results/medvault.medical
→ {
    "status": "current",          // current | stale | pending | failed | none | out_of_scope
    "run": {
      "run_id": "c3e9…",
      "profile_version": "a91f03c2",
      "content_hash": "sha256:9b2e…",
      "provider": "anthropic",
      "model_requested": "claude-…",
      "model_used": "claude-…",     // may differ: server-side fallback
      "status": "done",             // done | failed | running
      "trigger": "new_file",        // new_file | backfill | shared
      "attempt": 1,                 // bumps when a failed run is retried
      "error": null,                // a sentence, when status is failed
      "tokens": { "in": 18233, "out": 2210 },
      "started_at": "…", "finished_at": "…",
      "output": { …validated against the schema… }
    }
  }
```

- *stale* returns the latest older run in `run`, so an app always has
  something to show.
- **Providers:** `anthropic` (Claude reads the PDF or image directly; output
  constrained to the schema; server-side refusal fallback on, so `model_used`
  can differ from `model_requested`; default model `claude-opus-5-5`),
  `ollama` (local vision model; PDFs rendered to page images with poppler;
  `model.name` required; `KB_OLLAMA_URL`), and `mock` (schema-valid empty
  output, no cost — for development).
- **Failures are not retried automatically** — a paid model must not loop.
  `result.failed` carries the run; a backfill retries failed and stale alike.
- **Per-field pages are a schema convention, not a kb feature.** kb records
  run-level provenance; a profile that wants a page per item puts a `page`
  field in its schema, as MedVault's already does.
- `result.ready` / `result.failed` appear in `/v1/changes` with `document_id`,
  `profile`, `profile_version` and `run_id`, so an app learns about results the
  same way it learns about files.

### 5.7 Search and the shared layer (next milestone)

```
GET  /v1/documents/{id}/text | /toc | /summary | /entities | /dates
GET  /v1/documents/{id}/pages/{n}            page image (PNG)
POST /v1/search  { query, source_id?, path_prefix?, mode: fts|vector|hybrid }
→ [ { document_id, page, snippet, score } ]   // filtered to grants
```

### 5.8 MCP

kb's MCP server is a thin adapter over the same service layer as `/v1`, with
the same token and grants: `list_documents`, `document_history`, `read_text`,
`read_page`, `search`, `get_result`. It exposes content, never domain meaning.
Each app's MCP exposes its own domain model and links back to kb
`document_id`s.

---

## 6. Corrections

kb holds what the AI said; the app holds what a person verified.

- An app row derived from a run stores that `run_id`.
- A correction is stored in the app against `(run_id, field)` with the value
  and who verified it.
- When a newer run arrives (backfill, or a new file version), the app merges:
  **verified values win**; unverified values take the new output; differences
  can be surfaced for review.

---

## 7. MedVault on kb

### The flow

1. The user drops a PDF into `Medical/Ammi/` in Nextcloud.
2. kb's scan of the watched path sees it, mints a `document_id`, and (once
   profiles exist) runs `medvault.medical`.
3. MedVault polls `/v1/changes`, sees `created` then `result.ready`, maps the
   folder `Ammi` to the person Ammi, fetches the result and writes
   labs/medications/conditions with `kb_document_id`, `kb_run_id` and page.
4. "View original" in MedVault streams `/v1/documents/{id}/content`.
5. The user later reorganises folders in Nextcloud. kb reports `moved` with the
   same `document_id`; MedVault updates the path, re-maps the person if the
   folder changed, and runs nothing.

### Migration

1. **Now (in MedVault):** read-only — no filing, no moving, no upload; people
   mapped to watched folders; MCP endpoint. It still reads WebDAV directly as a
   stopgap.
2. **When kb §5.1–5.5 land:** create a MedVault token in kb with a grant on the
   medical folder; replace MedVault's WebDAV reads with `/v1/documents`,
   `/v1/changes` and `/content`. MedVault drops its WebDAV credentials.
3. **When kb §5.6 lands:** MedVault registers `medvault.medical` on startup and
   reads results instead of calling Claude. `api/src/ai/` is deleted; its logic
   lives in kb.
4. **Existing data:** documents are matched by `sha256` to kb `content_hash`
   (`sha256:` prefix). Whether to re-extract or import prior extractions as runs
   is open (§10).

---

## 8. The identity / education / career app on kb

| Need | Whose job | Change to kb |
|---|---|---|
| choose a schema by **document type**, not folder | kb classifies in the shared layer; profiles filter on type | classification artifact; `scope.types` |
| **one record from several files** (passport front/back) | the app, from folder layout plus kb facts | none; a multi-document run may come later |
| **phone photos** — HEIC, skew, glare | kb | image normalisation in the shared layer |
| the same person or employer across files | the app, over kb's entities | none |
| expiry dates, reminders | the app | none |
| identity numbers in results and embeddings | kb | local-only model on that profile; encryption (§10) |

The boundary holds: the app owns meaning, kb owns reading.

---

## 9. Security model

- **One holder of storage credentials: kb.** Encrypted at rest (Fernet,
  AES-128-CBC + HMAC) in the secret file; the key comes from `KB_SECRET_KEY` or
  `KB_SECRET_KEY_FILE`, never from the database or the data directory, so a
  copied database, data directory or backup does not yield a usable password.
  The UI can set a credential but never read it back.
- **Read-only by construction.** No code path in kb issues a write verb to a
  storage server (enforced by test).
- **Apps see grants, not the corpus.** Scoped tokens; 404 outside the grants;
  the same filter on changes, results, content and search.
- **Results are as sensitive as files.** kb's database holds extracted text and
  results; the operator API requires its own token off localhost (as today).

---

## 10. Open questions

1. **Local vs cloud AI per collection.** A profile names its model, but the
   shared layer also uses an LLM (summaries, classification). Should a source or
   path carry `ai: local | cloud` that every profile in it must honour?
2. **Encryption of results at rest.** Credentials are encrypted; extracted text,
   results and embeddings are not. Disk encryption is the floor; column-level
   encryption protects backups but rules out database-side search.
3. **Several watched paths per source.** Today a source watches one
   `root_path`; watching `/Medical` and `/Identity` on one account means two
   sources sharing a credential. A `watch_paths` list on one source is the
   cleaner end state.
4. **Existing MedVault data.** Re-extract through kb, or import as `imported`
   runs?
5. **Scan latency.** WebDAV has no push; kb polls (`refresh_seconds`). Is a
   minute acceptable, or does an app need a "scan now" call?
6. **Page images:** stored, or regenerated on request?

---

## 11. Milestones

**Slice 1 — the app contract without AI** *(built, Nov 26 2026: `kb.access`, `kb/api/v1.py`, encrypted `kb.secrets`; tests in `test_v1_api.py`, `test_secrets_encrypted.py`, `test_read_only.py`. Apps are managed with `kb app add/list/revoke`; a UI page for them is still to come.)*
- Encrypted secret store, key outside the database.
- Apps, scoped tokens, grants (`kb app add`).
- `/v1/sources`, `/v1/folders`, `/v1/documents`, `/v1/documents/{id}`,
  `/v1/changes`, `/v1/documents/{id}/content`.
- Verified end to end against MedVault's dev WebDAV (rclone, `generic`
  flavor) — see the README's "Run kb for an app".
- Read-only toward storage enforced by test.

**Slice 2 — profiles and results** *(built, Nov 27 2026: `kb/extraction/`,
profile and result routes in `kb/api/v1.py`, the `extract` job; tests in
`test_profiles.py`. Verified live through `kb up` against MedVault's dev
WebDAV with the `mock` provider. Not yet run against a paid Claude call or a
local vision model. The 30-day purge is not built — nothing is deleted yet,
which keeps results longer than promised, not shorter.)*
- Profiles, versions, runs; Anthropic and Ollama extractors in Python (ported
  from MedVault); pending/stale/current; backfill; `result.*` changes.
- 30-day retention for unreferenced content.
- Exit test: drop a PDF → one run → MedVault shows it; reorganise folders → a
  `moved`, **no second run**; the same PDF in two folders → **one run**; change
  the prompt → new files on the new version, old ones stale until backfill;
  delete and restore within 30 days → **no AI call**.

**Slice 3 — shared layer and MCP**
- Text layer, page images, classification, summaries, entities, dates.
- Postgres, chunks, embeddings, hybrid search.
- kb MCP server.

**Slice 4 — second app**
- The identity/career app; classification-gated profiles; image
  normalisation; the privacy decisions from §10.
