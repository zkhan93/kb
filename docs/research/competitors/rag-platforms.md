# Competitor sweep: modern open-source RAG / knowledge platforms

Question: **does any of them solve durable, source-independent file identity?**

Method: every repo was shallow-cloned and read locally (not from memory, not from
marketing pages). Repo metrics via the GitHub API on 2026-08-21. Every claim below
carries a file path, symbol name, or issue URL.

Screening question applied first to each product:

> Does it do incremental sync with external storage providers at all, or is it
> upload / one-shot-ingest only?

A product that only accepts pushed uploads cannot solve our problem — there is no
"source" whose renames it could survive — so it is dismissed in two sentences.

---

## Open WebUI (open-webui/open-webui)

**SCREEN: passes, barely — and in the most instructive way of anything in this
sweep.** It has a real incremental-sync path, but it is *browser-side* and keyed on
path. There is no server-side provider connector, no scheduler, no cursor.

149.5k stars, 21.8k forks, 391 contributors, `NOASSERTION` license (custom
Open WebUI license with a branding clause), v0.11.0 published 2026-07-27, pushed
2026-08-21. This is the most-installed product in the category by an order of
magnitude, so its data model is the de-facto industry answer — which makes it the
strongest single piece of evidence for our thesis.

### The sync mechanism, in full

`backend/open_webui/routers/knowledge.py:1822` `POST /{id}/sync/diff`. The client
sends a **manifest** of `{path, filename, checksum, size}`; the server diffs it
against the knowledge base and returns `added / modified / deleted / mkdir / rmdir`.

The identity key is stated literally in the code:

```python
# Index existing files by (path, filename) → {file_id, checksum}
indexed_files: dict[tuple[str, str], dict] = {}
...
indexed_files[(file_path, file_model.filename)] = {
    'file_id': file_model.id,
    'checksum': stored_checksum,
}
```

`checksum` is consulted **only to detect modification within an unchanged key**. If
the key changes, the file is not compared at all — the old key falls into `deleted`
and the new key into `added`.

The caller is the frontend, `src/lib/components/workspace/Knowledge/KnowledgeBase.svelte:677`
(`syncDirectoryHandler`) via `src/lib/apis/knowledge/index.ts:825`. It hashes locally
in the browser (`buildDirectoryManifest`), calls `sync/diff`, then calls
`sync/cleanup` with `[...diff.deleted, ...diff.modified.map(m => m.stale_file_id)]`
**before** uploading. Deletion happens first, upload second.

### A. Identity

- **A1 — no.** `File.id` is a per-upload UUID (`backend/open_webui/models/files.py:18`,
  `class File(Base)  # uploaded file record`). Nothing derives it from content or from
  a provider file id. `File.hash` (line 22) exists but is sha256 of the *extracted
  text*, computed after parsing (`routers/retrieval.py:1970`
  `hash = calculate_sha256_string(text_content)`) and used only in delete filters.
- **A2 RENAME — new document, full recompute.** `(path, "a.pdf")` disappears from the
  manifest and `(path, "b.pdf")` appears. Old row → `deleted`; `sync/cleanup`
  (`knowledge.py:1927`) calls `Knowledges.remove_file_from_knowledge_by_id`,
  `ASYNC_VECTOR_DB_CLIENT.delete(filter={'file_id': ...})`, then
  `ASYNC_VECTOR_DB_CLIENT.delete(filter={'hash': file.hash})`, then
  `Files.delete_file_by_id` and `Storage.delete_file(file.path)`. New row → re-upload
  bytes, re-parse, re-chunk, re-embed. Identical bytes, zero reuse.
- **A3 MOVE — same failure.** `path` is half the key; a move changes it.
- **A4 FOLDER RENAME — catastrophic.** Directory identity is reconstructed *as a
  string path* by walking `parent_id` and joining names
  (`directory_path_by_id[directory.id] = '/'.join(segments)`). Rename one parent and
  every descendant path changes, so every descendant file lands in `deleted` and
  again in `added`, and the old directory rows land in `rmdir`
  (`orphaned_directory_paths = set(directory_id_by_path) - required_directory_paths`).
  A folder rename re-embeds the entire subtree. This is precisely the case our
  connector contract is built to avoid.
- **A5 DELETE→RESTORE — hard delete, no tombstone.** `sync/cleanup` removes the DB
  row, the vectors, the per-file collection (`file-{file_id}`) and the storage blob.
  Restoring the file at source produces a brand-new UUID with no history.
- **A6 DUPLICATE — actively rejected, not reused.** `routers/retrieval.py:1649`:

  ```python
  # Check if entries with the same hash (metadata.hash) already exist
  ...
  if existing_file_id != metadata.get('file_id'):
      log.info(f'Document with hash {metadata["hash"]} already exists')
      raise ValueError(ERROR_MESSAGES.DUPLICATE_CONTENT)
  ```

  `DUPLICATE_CONTENT = 'Duplicate content detected. Please provide unique content to
  proceed.'` (`backend/open_webui/constants.py:110`). Identical bytes under a second
  file id are treated as a **user error**. This is the exact inverse of our duplicate
  test: content hash is used as a uniqueness constraint, never as a reuse key.

### B. Sync

- **B1 — client-driven full manifest every time.** The browser hashes every file in
  the picked directory on every sync; there is no delta feed. No Dropbox connector,
  no SharePoint connector. The only Microsoft integration is a browser *file picker*
  (`src/lib/utils/onedrive-file-picker.ts`, MSAL popup, `sharepointUrl` /
  `sharepointTenantId` config) — a one-shot "choose files and upload them", not a sync.
- **B2 — no cursor persisted anywhere.** No delta token, no watermark column. State
  is only "what rows exist now".
- **B3 — no webhooks.** No provider push endpoints.
- **B4 — the diff *is* the reconciliation**, but it reconciles against a manifest the
  client uploads, so it only works while a human has the folder open in a browser tab.
- **B5 — deletion detected by absence from the manifest**, then hard-deleted.
- Note a separate `external/connections` + `external/source/create` family
  (`knowledge.py:632-891`): that is a *retrieval proxy* to a third-party knowledge
  API, so identity is delegated entirely and Open WebUI stores no documents at all.

### C. History

None. No location history, no version history, no tombstones. `sync/cleanup` deletes.

### D. Architecture

- **D1 — tied to the row.** Vectors are filtered by `file_id` and stored in a
  per-file collection `file-{file_id}`; deleting the row destroys the derived work.
  There is a content hash, and it is used to *forbid* reuse (A6).
- **D2 — enrichment is not pluggable** in our sense: content extraction is a
  configured engine (Tika/Docling/external), not a DAG of processors.
- **D3 — a new connector is not a concept.** There is no connector interface to
  implement; you would be adding endpoints and frontend code.
- **D4 — vector store swappable, genuinely.** `VECTOR_DB_CLIENT` /
  `ASYNC_VECTOR_DB_CLIENT` abstract Chroma, Milvus, Qdrant, pgvector, Elastic, etc.
  This is the one dimension where Open WebUI is strong.

### F. Issue evidence (the strongest in the sweep)

- **#27987** (open) — *"Silent failures in background knowledge file processing:
  orphaned files, sync/diff re-upload loop, and a duplicate-content race that links
  zero or two copies"*. https://github.com/open-webui/open-webui/issues/27987
- **#28653** (open PR, fixes the above) — *"prevent duplicate uploads during knowledge
  sync"*. Its changelog confirms the key in prose: the diff now indexes exact
  `(path, filename, checksum)` matches so in-flight uploads count as unmodified.
  https://github.com/open-webui/open-webui/pull/28653
- **#20853** (closed) — *"RAG reindexing fails with 'Duplicate content detected' -
  cannot update existing documents"*. Content hash as a uniqueness constraint breaks
  legitimate reindexing. https://github.com/open-webui/open-webui/issues/20853
- **#18115** (closed) — `DUPLICATE_CONTENT` raised for genuinely different files.
  https://github.com/open-webui/open-webui/issues/18115
- **#17313** (closed) — *"File Hash Remains in DB after File Deletion"*: hard delete
  leaves the hash behind, so re-adding the same content is falsely rejected. A
  tombstone-shaped bug caused by not having tombstones.
  https://github.com/open-webui/open-webui/issues/17313
- **#26438** (closed) — removing a file from a knowledge base left its embeddings in
  Chroma. https://github.com/open-webui/open-webui/issues/26438
- **#28106 / #28339** — *"Reindex Knowledge Base Vectors never rebuilds per-file
  collections"*: derived work tied to two places at once, so they drift.
  https://github.com/open-webui/open-webui/issues/28106
- **#28094**, **#13225** — open PRs adding per-file and global reindex actions. The
  category's answer to a changed source is still "reindex everything".

A secondary observation: `uploadDirectoryEntries`
(`KnowledgeBase.svelte:613`) computes the diff and then loops
`for (const entry of manifest)`, uploading **every** entry regardless of the diff.
Only `syncDirectoryHandler` honours it.

**Verdict:** the largest knowledge base in open source keys document identity on
`(path, filename)`, hard-deletes on any key change, and treats identical content as
an error. It is the reference implementation of the problem we exist to fix.

**Threat to us: low as a competitor, high as a distribution channel.** It cannot
solve durable identity without redesigning its file model, but its 149k-star install
base is where our value would be felt. Its `external/connections` retrieval-proxy API
is a ready-made surface for us to plug into as the source of truth behind it.

---

## AnythingLLM (Mintplex-Labs/anything-llm)

**SCREEN: passes for non-storage sources only.** It has a real background re-sync
worker (`server/jobs/sync-watched-documents.js`, table `document_sync_queues`) that
polls a document's original source and re-embeds when the content changed. But the
watchable set is `["link","youtube","confluence","github","gitlab","gitea","drupalwiki"]`
(`server/models/documentSyncQueue.js:13`) — **no Dropbox, no SharePoint/OneDrive, no
Google Drive, no local folder**, and uploaded files are explicitly unwatchable
(`canWatch` returns false unless `chunkSource` starts with one of those schemes,
line 72). It is also gated behind `featureKey: "experimental_live_file_sync"`.

65k stars, 223 contributors, MIT, v1.16.0 published 2026-08-13, pushed 2026-08-21.
Healthy and very active.

### A. Identity — and the single best piece of code-level evidence in this sweep

- **A1 — no.** `workspace_documents.docId` is `uuidv4()` at insert
  (`server/models/documents.js:119`), and the row also carries `filename` and
  `docpath` (`server/prisma/schema.prisma:~30`). The id is durable across content
  edits of a *watched* document, because the sync worker updates in place. It is not
  durable across anything happening at the source's namespace.

- **The embedding cache is keyed on the PATH, not the content.**
  `server/utils/files/index.js:266`:

  ```js
  async function cachedVectorInformation(filename = null, checkOnly = false) {
    if (!filename) return checkOnly ? false : { exists: false, chunks: [] };
    const digest = uuidv5(filename, uuidv5.URL);
    const file = path.resolve(vectorCachePath, `${digest}.json`);
  ```

  and the comment above `storeVectorResult` (line 284) states the design outright:

  > filename is the fullpath to the doc so we can compare by filename to find cached matches.

  This is our thesis rendered as one line of production code. AnythingLLM built exactly
  the right *mechanism* — a persistent chunk+vector cache to "save on embed costs" —
  and then keyed it on the one thing that is not stable.

- **A2 RENAME — new document, cache miss, full re-embed.** `uuidv5(filename)` changes,
  so `cachedVectorInformation` misses and every chunk is re-embedded. There is no
  content hash anywhere in the cache path.
- **A3 MOVE — same.** `docpath` is part of the digest input.
- **A4 FOLDER RENAME — every descendant misses the cache.** Documents live under
  `documents/<folder>/<file>.json`; rebasing the folder invalidates the whole subtree.
- **A5 DELETE→RESTORE — hard delete.** `purgeSourceDocument` (`files/index.js:~298`)
  removes the file, and `purgeVectorCache` removes the cache entry. No tombstone. A
  dedicated `server/jobs/cleanup-orphan-documents.js` exists to sweep up what the
  model cannot keep consistent.
- **A6 DUPLICATE — embedded twice.** Two paths with identical bytes produce two
  different `uuidv5` digests and two independent embed runs. Cross-provider reuse is
  not expressible.
- Related smell: when a watched document changes, the worker propagates to other
  workspaces by matching on **`filename`**
  (`sync-watched-documents.js`: `Document.where({ id: { not: document.id }, filename: document.filename })`).
  Filename is load-bearing identity in a second place.

### B. Sync

- **B1 — per-document polling, no discovery.** `DocumentSyncQueue.staleDocumentQueues()`
  picks rows whose `nextSyncAt` has passed; each one re-fetches its own
  `chunkSource` via the collector's `/ext/resync-source-document`. Because the unit of
  sync is a document you already added, **new files at the source are never
  discovered and deleted files are never noticed.** There is no folder crawl.
- **B2 — no cursor.** State is `lastSyncedAt` / `nextSyncAt` / `staleAfterMs`
  (default 7 days, min 1 hour, `DOCUMENT_SYNC_STALE_AFTER_MS`). Change detection is a
  full-text equality test: `if (currentDocumentData.pageContent === newContent)`.
- **B3 — no webhooks.** B4 — no reconciliation. B5 — deletion at source is not
  detected; five consecutive fetch failures merely `unwatch()` the document.
- On change: `deleteDocumentFromNamespace(...)` then `addDocumentToNamespace(..., true)`
  where the trailing `true` is `skipCache` — it deliberately bypasses and rewrites the
  cache. Full re-embed, always.

### C. History
None. No location history, no version history, no tombstones. `document_sync_executions`
logs sync *runs*, not document lineage.

### D. Architecture
- **D1 — cached, by path.** See above. The cache exists; the key is wrong.
- **D2 — extensions are pluggable** (`collector/utils/extensions/`: Confluence,
  DrupalWiki, ObsidianVault, PaperlessNgx, RepoLoader, WebsiteDepth, YoutubeTranscript),
  but a new one must also be added to `validFileTypes` and `canWatch` by hand — the
  comment at `documentSyncQueue.js:12` says so.
- **D3 — moderate**: collector extension + `resync-source-document` branch + two
  hardcoded lists. The connector reaches straight into the document model, so there is
  no isolation of the kind our layering test enforces.
- **D4 — vector store swappable**, broad support (`server/utils/vectorDbProviders`).

### F. Issue evidence
- **#1195** (open, long-lived) — *"Ability to re-upload a document in a way to replaces
  the previous vector embeddings instead of creating duplicates."* Users asking for
  identity-preserving re-ingest and not getting it.
  https://github.com/Mintplex-Labs/anything-llm/issues/1195
- **#1458** (closed) — *"Refreshable data sources"*: the request that became the
  experimental watch feature. https://github.com/Mintplex-Labs/anything-llm/issues/1458
- **#3888** (open) — *"Enhanced Document Organization in Workspaces (Folders, Tags/Categories)"*
  — folders are being asked for but do not exist as first-class entities, so a
  folder-rename test is not even expressible yet.
  https://github.com/Mintplex-Labs/anything-llm/issues/3888
- **#5698** (open) — streaming vector-cache reads/writes for very large documents:
  the path-keyed JSON cache is straining. https://github.com/Mintplex-Labs/anything-llm/pull/5698

**Verdict:** the closest anyone in this list comes to our idea — a persistent embedding
cache plus a change-detecting re-sync worker — and it keys the cache on
`uuidv5(fullpath)` and polls per-document with no discovery. It solves "the web page
changed", not "the file moved".

**Threat to us: low.** Different problem (chat over sources), no storage providers, and
its identity model would have to be rewritten. Its `cachedVectorInformation` is the
best single artifact to cite when explaining why content-hash keying matters.

---

## Verba (weaviate/Verba)

**SCREEN: fails, and the project is dead.** The repository is `archived: true` via the
GitHub API and the README's first line reads *"Project Discontinued — Repository
Archived"*, stating it will receive no further updates and that issues and PRs are no
longer reviewed (`README.md:4-6`). Ingest is one-shot readers only —
`goldenverba/components/reader/` contains `BasicReader`, `HTMLReader`, `GitReader`,
`FirecrawlReader`, `UnstructuredAPI`, `AssemblyAIAPI`, `UpstageDocumentParse` — with no
scheduler, no cursor, no delta token, and no storage-provider connector anywhere in
`goldenverba/`.

7.7k stars, BSD-3-Clause, last release v2.1.3 on 2025-07-14. Not a competitor; a
cautionary tale about demo-grade RAG apps.

**Verdict:** dismissed. **Threat to us: none.**

---

## Trieve (devflowinc/trieve)

**SCREEN: fails for storage providers, but its identity model is worth recording.**
Trieve is a search/RAG *API* over Postgres+Qdrant: you POST chunks or upload files.
Its only recurring ingest is a **web** crawl — `crawl_requests` with `interval` and
`next_crawl_at` (`server/src/data/models.rs:9951` `struct CrawlRequestPG`), driven by
`server/src/bin/crawl-cron-job.rs`. There is no Dropbox, SharePoint, OneDrive or Google
Drive code in the repo at all (grep for those strings across `*.rs` returns nothing).

2.7k stars, MIT, 54 contributors — but **pushed 2026-01-25** and the newest release is
a Helm chart from 2025-03-07, with zero commits in the last 90 days and only 3 open
issues. Effectively dormant.

### The one relevant idea: client-supplied `tracking_id`

`tracking_id: Option<String>` appears on chunks, groups, files and users
(`server/src/data/models.rs:375, 459, 508, 767, 912`), and ingest supports
`upsert_by_tracking_id` (`server/src/operators/chunk_operator.rs:639`). On upsert
(`insert_chunk_metadata_query`, line 1003):

```rust
let mut update_chunk = chunk_data.clone();
update_chunk.id = existing_chunk.id;
update_chunk.created_at = existing_chunk.created_at;
update_chunk.qdrant_point_id = existing_chunk.qdrant_point_id;
```

So Trieve **preserves the row id and the Qdrant point id** across an upsert. That is
genuinely the right shape — and it is the only product here that lets an external
system own identity.

But: **A1 is delegated, not solved.** Trieve has no opinion about what a document is;
the caller must invent and maintain the stable key. And **derived work is always
recomputed**: in `server/src/bin/ingestion-worker.rs` the insert happens at line 574
and `get_dense_vectors(...)` at line 613 — embeddings are computed on every upsert,
with no content-hash gate anywhere. A2–A6 therefore all reduce to "whatever the caller
does", and every re-assertion costs a full embed. There is no location history, no
version history, and deletion is handled by a `delete-worker.rs` (hard delete).

D4 is not applicable — Qdrant is hardwired. D2 is weak: chunking is the caller's job.

**Verdict:** not a competitor and not a solution; a chunk store that would let us own
identity by passing our `document_id` as `tracking_id`.

**Threat to us: none.** Dormant, and it explicitly declines to answer the identity
question.

**As a possible Layer 4:** attractive on paper (`tracking_id` upsert semantics, good
hybrid search), disqualified in practice by seven months without a commit.

---

## Quivr (QuivrHQ/quivr) — the most important entry in this sweep

**SCREEN: the current repo fails; a deleted earlier version passes.** `main` today is
only `core/` — an "opinionated RAG" library (`README.md`: *"This is the core of Quivr,
the brain of Quivr.com"*) with no sync directory at all (`find . -type d -name '*sync*'`
returns nothing). But at tag **v0.0.322** the repo contained
`backend/api/quivr_api/modules/sync/` with **Azure (SharePoint/OneDrive via Graph),
Dropbox, Google Drive, GitHub and Notion** connectors. Somebody already built the thing
we are building, and then deleted it.

39.4k stars, 116 contributors, but **last push 2025-07-09** — thirteen months. Newest
release `core-0.0.33` (2025-02-04). Open issue **#3681 "Is this project abandoned?"**
(https://github.com/QuivrHQ/quivr/issues/3681) and **#3432 "Why was the frontend
deleted, and project structure changed?"**
(https://github.com/QuivrHQ/quivr/issues/3432).

### What the deleted sync module actually did

Source read from the v0.0.322 tag.

**A1 — no durable id.** `entity/sync_models.py` has two file records. `SyncFile`
carries the provider's `id` and `parent_id` — the right raw material. But the record
that gets *persisted for matching*, `DBSyncFile`, is:

```python
class DBSyncFile(BaseModel):
    id: int
    path: str
    syncs_active_id: int
    last_modified: str
    brain_id: str
    supported: bool
```

`path` is the key. The provider file id is never stored as the identity anchor.

**And the code says so, in a comment**, at `utils/syncutils.py:44`:

```python
# NOTE: we are filtering based on file path names in sync  !
def filter_on_supported_files(
    files: list[SyncFile], existing_files: dict[str, DBSyncFile]
) -> list[Tuple[SyncFile, DBSyncFile | None]]:
    res = []
    for new_file in files:
        prev_file = existing_files.get(new_file.name, None)
```

There is even a latent inconsistency in that lookup: the dict is built as
`existing_files = {f.path: f for f in list_existing_files}` (line 235) but indexed by
`new_file.name` (line 50) — path keys, name lookups. Path-as-identity produced a bug in
its own matching function.

- **A2 RENAME — new document, full recompute.** New name → `prev_file is None` → treated
  as brand new. `process_sync_file` (line 146) then uploads to
  `storage_path = f"{brain_id}/{downloaded_file.file_name}"` (a filename-derived blob
  path) and unconditionally fires `celery.send_task("process_file_task", ...)`. Note
  `DownloadedSyncFile.file_sha1()` **is defined** in `sync_models.py` and is not
  consulted anywhere on this path: they computed a content hash and did not use it to
  gate reprocessing.
- **A3 MOVE / A4 FOLDER RENAME — same, and worse.** Sync is scoped to
  `sync_active.settings["folders"]` (provider folder ids), so a folder rename keeps the
  folder id but changes every child path — the entire subtree re-downloads and
  re-embeds.
- **A5 DELETE→RESTORE — no tombstone, and it caused a filed bug.** Issue **#3302
  "BUG: folder syncing add removed file"** describes the exact failure in the reporter's
  own steps: a user removes a file from the brain, the file is then modified at source,
  the sync runs, checks whether the knowledge is in the DB, finds `False`, and re-adds
  it. https://github.com/QuivrHQ/quivr/issues/3302 — a tombstone would have made this
  impossible.
- **A6 DUPLICATE — not handled.** Issue **#3188 "[Backend] Deduplicate file in same
  folder"**. https://github.com/QuivrHQ/quivr/issues/3188

**B1 — full re-crawl, per connector, and they left the delta APIs on the table.**
- *SharePoint/OneDrive*: `utils/sync.py:416-427` calls
  `graph.microsoft.com/v1.0/me/drive/root/children`,
  `/me/drive/items/{folder_id}/children`, `/sites/{site_id}/drive/root/children`.
  **`/delta` is never called** — Microsoft Graph's delta feed with its `deltaLink` (the
  one API that would have made renames and deletions observable) is unused.
- *Dropbox*: `utils/sync.py:656-663` calls `files_list_folder` then loops
  `files_list_folder_continue(list_metadata.cursor)` **only while `has_more`** — the
  cursor is used for pagination inside one listing and then discarded. Dropbox's
  `files_list_folder_continue` against a *saved* cursor is precisely the delta
  mechanism, and it is thrown away every run. A grep for persisted cursors across the
  sync module returns nothing.

**B2 — the only persisted state is a timestamp watermark.** `SyncsActive.last_synced`
plus `sync_interval_minutes`, consumed by `should_download_file`
(`utils/syncutils.py:56`):

```python
should_download = (
    last_updated_sync_active is None
    or file_last_modified_utc > last_updated_sync_active
)
```

Re-list everything, then filter by mtime. Note this is also why a rename is invisible:
on most providers a rename does not bump `last_modified`, so a renamed file may not even
re-download — it just silently drifts out of the index under its old path.

**B3 — no webhooks.** **B4 — no reconciliation** (nothing iterates `existing_files` for
entries absent from the listing). **B5 — deletion at source is never detected**;
`grep -n 'delete\|remove\|missing\|absent' utils/syncutils.py` returns nothing.
Issue **#3239 "Slow Sync fetch file"** (https://github.com/QuivrHQ/quivr/issues/3239)
is the predictable cost of re-listing.

**C. History** — none. No location history, no versions, no tombstones.

**D1 — derived work tied to the knowledge row**, keyed by a filename-derived storage
path. **D3 — a new connector was expensive**: `utils/sync.py` is a 1,220-line file with
every provider inlined, and connectors reached directly into the notification service,
the knowledge service and Celery. The source comments admit the design was collapsing:
*"TODO: why knowledge + syncfile, drop syncfile ... FIXME: Simplify this logic in KMS
plzzz"* and *"TODO: all of this should be rewritten"* (`sync_models.py:76`).

**Verdict: the strongest validation of our thesis available.** A 39k-star, well-funded
team shipped multi-provider sync — including SharePoint and Dropbox — keyed it on
`path`/`name`, watermarked it on `last_modified`, never used Graph `/delta` or a
persisted Dropbox cursor, accumulated exactly the bugs our test matrix predicts
(#3302 re-adding a deleted file, #3188 duplicates, #3239 slowness), left `file_sha1()`
computed and unused, and then **deleted the entire module** and retreated to being a RAG
library. The problem, not the market, is what defeated them — and the failure mode is
architectural, precisely the one our layering rule and content-hash cache are designed
to prevent.

**Threat to us: none (abandoned). Value to us: very high** — the clearest evidence that
this problem is real, hard, and unsolved, and a specific list of the design mistakes to
avoid.

---
All findings from shallow clones under `scratchpad/rag/src/{ragflow,r2r,morphik}` (cloned 2026-08-21) plus `gh api`.

---

## R2R (SciPhi-AI/R2R)

**SCREEN: FAIL — upload/one-shot ingest only.** The only ingest entrypoints are `POST /v3/documents` taking `file: UploadFile` / `raw_text` / `chunks` (`r2r/py/core/main/api/v3/documents_router.py:182-260`), and there is no connector, crawler, or external-provider code anywhere: grepping the whole repo for `dropbox|sharepoint|onedrive|google drive` matches exactly one file, an example dataset (`py/core/examples/data/yc_companies.txt`). `py/core/providers/` contains only auth/crypto/database/email/embeddings/file/ingestion/llm/ocr/orchestration/scheduler — `providers/file/s3.py` is a *blob storage backend* for already-uploaded files (`S3FileProvider._get_s3_key(document_id)`, `upload_fileobj`), not a source to crawl; `providers/scheduler/apscheduler.py` is a bare `add_job` wrapper with no sync job registered. No cursor, delta token, or reconciliation exists in the codebase.

**Worth recording anyway — R2R is the anti-thesis in code.** Document identity is literally derived from the filename:

```python
# r2r/py/shared/utils/base_utils.py:148
def generate_document_id(filename: str, user_id: UUID) -> UUID:
    safe_filename = filename.replace("/", "_")
    return _generate_id_from_label(f"{safe_filename}-{str(user_id)}")
```

called at `py/core/main/api/v3/documents_router.py:385,489,495`. So re-uploading `contract.pdf` after renaming it to `contract-v2.pdf` produces a **different UUID and a second document row**, and the `documents` table (`py/core/providers/database/documents.py:94`) has `id`, `title`, `version`, `size_in_bytes` — **no content hash column at all**, so no dedup and no derived-work cache. `version` exists but is a per-document string bumped on `update`, not a location or path history.

License MIT. Health: **effectively stalled** — last push 2025-11-07, last release `v3.6.5` on 2025-06-06 (over 14 months before today), 7,973 stars, 123 open issues.

**Verdict:** Push-only ingestion with filename-derived document IDs — the exact failure mode `kb` exists to fix, and unmaintained besides.
**Threat to us: none** — no external-source sync at all, and its identity model is strictly worse than ours.

---

## Morphik (morphik-org/morphik-core)

**SCREEN: FAIL — connectors are an interactive file-picker, not a sync engine.** The `BaseConnector` ABC exposes only `get_auth_status / initiate_auth / finalize_auth / list_files(path, page_token) / download_file_by_id / get_file_metadata_by_id / disconnect` (`morphik/ee/services/connectors/base_connector.py:57-89`) — `page_token` there is UI pagination for browsing, not a delta cursor. Ingestion is one file per explicit user click: `POST /connectors/{type}/ingest` → `ConnectorService.ingest_file_from_connector(connector_type, file_id, ...)` downloads that one file and calls `ingestion_service.ingest_file_content(...)` (`ee/services/connector_service.py:49-93`); a repo-wide grep for `start_page_token|changes().list|delta|resync|watcher|incremental|reindex` across `core/` and `ee/` returns **zero hits**, and there is no scheduler, cron, or webhook receiver for connectors. Only three connectors exist at all: Google Drive, GitHub, Zotero (`ee/services/connectors/`).

Supporting detail: identity is a fresh random UUID per ingest — `external_id=external_id or str(uuid.uuid4())` (`core/services/ingestion_service.py:587`), with the provider file id kept only as loose metadata (`final_metadata = {"source": connector_type, "connector_file_id": file_id}`, `ee/services/connector_service.py:74`) that nothing ever queries for reconciliation. Storage keys are also random (`storage_key = f"ingest_uploads/{uuid.uuid4()}/{safe_filename}"`, line 381). So **clicking the same Drive file twice creates two unrelated documents**; a rename at source is invisible because nothing re-reads the source. Google Drive OAuth tokens are `pickle.dump`ed to a per-user file path (`ee/services/connectors/google_drive_connector.py:_save_credentials`), which is itself a sign this is a demo-grade integration.

License: GitHub reports `NOASSERTION` — the `LICENSE` file is **not** a standard OSI license, and the `ee/` directory (which is where *all* connector code lives) is a separately-gated enterprise tree, so the connector feature is not plainly Apache/MIT-usable. Health: 3,708 stars, last push 2026-07-23 (~1 month stale), **zero GitHub releases ever**, 61 open issues.

**Verdict:** A browse-and-pull file importer with random per-ingest UUIDs and no delta machinery whatsoever; the connectors also sit behind a non-OSI `ee/` license.
**Threat to us: none** — it does not attempt the problem, and its identity model (fresh uuid4 per ingest, duplicate rows on re-ingest) is worse than R2R's.

---

## RAGFlow (infiniflow/ragflow)

**SCREEN: PASS — and it is a real, serious, actively-built incremental sync engine.** There is a dedicated Go syncer service (`internal/syncer/`, run via `cmd/ragflow_server.go --syncer`) with a NATS/JetStream-driven scheduler, per-`(connector_id, kb_id)` locking, fixed sync windows, resumable checkpoints, fingerprint-based skip, lazy download, and a separate PRUNE pipeline for source-side deletion. 27 registered Go connectors including **Dropbox, SharePoint, Google Drive, Google Cloud Storage, R2, WebDAV, Confluence, Notion, Jira, Slack, MySQL/PostgreSQL** (`internal/syncer/connector/builtin.go:28-52`), plus 36 older Python connectors in `common/data_source/` (incl. `onedrive_connector.py`, `azure_blob_connector.py`, `box_connector.py`, `seafile_connector.py`, `salesforce_connector.py`). `internal/syncer/README.md` is a 600-line architecture doc for it. **This is the closest thing to a direct competitor in this group and it must be taken seriously.**

### A. IDENTITY

**A1 — Durable, path-independent document id: YES, and it is exactly our design.** Document IDs are derived from the *provider's* stable object id, never from path or filename:

```go
// internal/service/sync_document_id_resolver.go:66-84
func (r *DocumentIDResolver) Resolve(ctx, kbID, connectorID, sourceType, sourceID string) (ResolvedDocumentID, error) {
    legacyID := Hash128(connectorID + ":" + sourceID)
    newID     := Hash128(kbID + ":" + connectorID + ":" + sourceID)
    ...
}
// Hash128 = xxh3.Hash128 hex (line 29)
```

The connector layer is explicitly forbidden from minting IDs — README: *"`SourceID` is the core of delete-sync, ID compatibility, and idempotent upserts. It must be stable across sync runs and unique within a connector"*, and *"Do not write to the RAGFlow DB, create final document IDs, persist checkpoints, or trigger parsing inside a connector."* Per-connector `SourceID`s are provider ids, not paths:
- Dropbox: `"dropbox:" + f.ID` (`connector/dropbox.go:485`)
- SharePoint: `driveID + ":" + itemID` (`connector/sharepoint.go:557`)
- Google Drive: the `webViewLink`, i.e. `https://drive.google.com/file/d/{fileID}/view` with query/fragment stripped (`connector/google_drive.go:1067-1093`)

The filename is a separate, purely cosmetic field (`SemanticIdentifier`), normalized for display only (`connector/fingerprint.go:syncSourceDocumentFilenameFromDocument`).

**A2 — RENAME TEST: same document row, but the answer on re-embedding is per-connector, and Google Drive fails it.** `SyncRunner.processDocument` resolves the id, then skips all work only if the fingerprint matches:

```go
// internal/syncer/sync_runner.go:344-351
resolved, err := r.idResolver.Resolve(ctx, kb.ID, connector.ID, sourceType, sourceDocument.SourceID)
if sourceDocument.Fingerprint != "" && resolved.StoredFingerprint == sourceDocument.Fingerprint {
    return DocumentUpsertResult{DocID: resolved.DocID, Action: DocumentActionSkipped}, nil
}
```

The stored fingerprint lives in `document.content_hash` (`internal/entity/document.go:41`, Python migration comment: *"xxhash128 of document content for change detection"* — `api/db/db_models.py:1339`). But what gets written into that column is the connector's fingerprint if it supplied one, and only falls back to a real content hash otherwise:

```go
// internal/service/document/sync_document.go:59-62
contentHash := input.SourceDocument.Fingerprint
if contentHash == "" {
    contentHash = contentHashHex(input.SourceDocument.Blob)
}
```

And Google Drive's fingerprint **includes the filename**:

```go
// internal/syncer/connector/google_drive.go:1095-1105
func (f googleDriveFile) fingerprint() string {
    return stableFingerprint(map[string]any{
        "id": f.ID, "name": f.Name, "mime_type": f.MimeType,
        "modified_time": f.ModifiedTime, "created_time": f.CreatedTime,
        "size": f.Size, "md5": f.MD5Checksum, "owners": f.ownerEmails(),
    })
}
```

So a Google Drive rename → fingerprint mismatch → `updateSyncDocument` → `afterSyncDocumentUpsert(..., rerun=true)` → `StartParseDocuments(..., StartParseOptions{RerunWithDelete: true})` (`sync_document.go:198`) → `clearDocumentParseResults` → `deleteSourceChunks(ctx, tenantID, doc.KbID, doc.ID)` + `clearDocumentAndKBCountersForRerun` (`internal/service/document/document_parse.go:36-115`), i.e. **all chunks and embeddings for that document are deleted from the chunk store and recomputed from scratch, for a pure metadata rename.** The document id survives; the derived work does not. This is precisely the waste `kb` claims to eliminate, present in their newest and most-featured connector.

By contrast:
- **Dropbox passes cleanly.** `Fingerprint: contentFingerprint(blob)` (`connector/dropbox.go:170`) — a pure xxh3-128 of the bytes. Rename or move → same `dropbox:{id}`, same content hash → `Action: Skipped`, zero re-embedding. (Cost: it must download every file every sync to compute the hash — no lazy `FetchRef`.)
- **SharePoint also passes, by accident.** It sets no `Fingerprint` at all (`connector/sharepoint.go:599-607` builds `SourceDocument` with `Blob` and no `Fingerprint`), so the runner's skip is bypassed (`Fingerprint != ""` is false) but the sink's fallback `contentHashHex(blob)` produces a true content hash, and `sync_document.go:69-75` short-circuits to `Skipped` when `*existing.ContentHash == contentHash`. Same outcome, one wasted DB round-trip, and — like Dropbox — a full download of every file on every sync cycle.

**A3 — MOVE TEST (different folder, same name): passes for all three.** No `SourceID` incorporates a path. One caveat for Dropbox: `SemanticIdentifier` (the display name, hence `document.name`) is path-derived *only when names collide* — `dropboxSemanticIdentifier` returns `file.Name` normally, but the slash-joined relative path when `nameCounts[file.Name] > 1` (`connector/dropbox.go:535-544`). Since Dropbox's fingerprint is content-only, that name change never triggers a re-embed; but it means the displayed name of an untouched document can change when an unrelated file elsewhere is renamed into a collision.

**A4 — FOLDER-RENAME TEST: no subtree orphaning.** Google Drive scoping is by **folder ID**, extracted from URLs at config time (`sharedFolderIDs: googleDriveIDsFromURLs(stringConfig(config["shared_folder_urls"]))`, `connector/google_drive.go:107-109`; enumeration by `'{parentID}' in parents`, line 399), so renaming a parent folder changes nothing. Dropbox config has no path scoping at all (only `credentials`, `batch_size`, `allow_images` — `connector/dropbox.go:58-62`). SharePoint scopes by `drive.ID`. **They pass this test.** Note however that a *Drive* folder rename does bump `modifiedTime` on the folder but not its children, so children are untouched — the exposure is only the per-file rename in A2.

**A5 — DELETE→RESTORE TEST: hard delete, no tombstone, no resurrection of derived work.** PRUNE collects a full slim snapshot and deletes anything not in the retain set:

```go
// internal/service/sync_prune_service.go:48-67
func (s *SyncPruneService) DeleteStale(ctx, taskContext, retain map[string]struct{}) (int64, error) {
    ... if _, ok := retain[docID]; ok { continue }
        if err = s.deleter.DeleteDocument(ctx, docID); err != nil { ... }
}
// :80-83 retain set covers BOTH id schemes
func AddRetainDocumentID(retain map[string]struct{}, kbID, connectorID, sourceID string) {
    retain[Hash128(connectorID+":"+sourceID)] = struct{}{}
    retain[Hash128(kbID+":"+connectorID+":"+sourceID)] = struct{}{}
}
```

The `document` table has **no `deleted_at` / tombstone column** — `internal/entity/document.go:23-44` is `id, thumbnail, kb_id, parser_id, pipeline_id, parser_config, source_type, type, created_by, name, location, size, token_num, chunk_num, progress, progress_msg, process_begin_at, process_duration, content_hash, suffix, run, status`; `status` is the `'0'/'1'` enable flag, not a delete marker. Restoring a file at source therefore re-derives the *same* document id (deterministic hash of the provider id — a genuine strength) but the row, chunks, and embeddings were physically removed, so **restore = full re-parse and re-embed**. PRUNE is also opt-in: the scheduler only schedules it when `sync_deleted_files` is true in the connector config (README, PRUNE section), so by default deleted source files stay searchable forever.

**A6 — DUPLICATE TEST: no reuse, at either level.** `content_hash` is checked only against *the same document row* (`GetFingerprintsByIDs(kbID, sourceType, [legacyID, newID])`, `sync_document_id_resolver.go:127-146`; `existing.ContentHash == contentHash` in the sink). There is no content-hash-keyed cache of chunks, embeddings, or summaries anywhere: the id is namespaced by `kb_id + connector_id`, so **the same file synced into two knowledge bases, or reachable through two connectors, is parsed and embedded twice**; identical bytes at two Dropbox paths are two `dropbox:{id}`s and are embedded twice. The one content-addressed store in the repo is unrelated — `api/db/services/file_commit_service.py:293-300` writes wiki commit blobs to `.objects/{sha256}` — that dedups *raw bytes* for the wiki version store, not derived work.

### B. SYNC

**B1 — Delta, per connector, with a fixed window.** `OpenSync` receives `SyncRequest{FromBeginning, WindowStart, WindowEnd, Fingerprints, Resume}`; README: *"`OpenSync` receives a fixed window. Do not keep expanding the window with 'current time' inside `NextBatch`."*
- **Dropbox: real API delta.** `/files/list_folder` + `/files/list_folder/continue` with a server cursor (`connector/dropbox.go:224-231`), filtered by `request.WindowStart` (line 110) against `server_modified` (line 507).
- **SharePoint: NOT a delta crawl.** It enumerates drives and filters client-side — `if s.request.WindowStart != nil && !modified.After(*s.request.WindowStart) { ... }` (`connector/sharepoint.go:739`) — i.e. it walks the full drive listing every cycle and **downloads each file's `Blob` eagerly** to build the document (`sharepoint.go:602`, `Blob: blob`), then discards it if the content hash matches. Microsoft Graph's `/delta` endpoint is not used (zero `delta` hits in the file).
- **Google Drive: server-side window, lazy download.** Query-level `modifiedTime` window + `pageToken` pagination (`connector/google_drive.go:323-364`), with `FetchRef` so content is only downloaded when the runner decides an upsert is needed (`sync_runner.go:353-362`) — architecturally the best of the three, and the one whose fingerprint choice then throws the benefit away on rename.

**B2 — Cursors are persisted, in two places, with a real gap.** The durable waterline is `sync_logs.poll_range_start` / `poll_range_end` (`internal/entity/connector.go`, `SyncLogs` struct; also read on the Python path at `rag/svr/sync_data_source.py:132,186,223`), committed by `CompleteSync`. The intra-run resume checkpoint (`SyncCheckpoint{Cursor, SourceID, UpdatedAt}`) goes to a `SyncCheckpointStore` that **defaults to in-memory** and is only durable if the configured message queue happens to implement the interface:

```go
// internal/syncer/syncer.go:79-81
checkpoints := SyncCheckpointStore(newMemorySyncCheckpointStore())
if store, ok := messageQueue.(SyncCheckpointStore); ok { ... }
```

So on a non-NATS-KV deployment a crashed sync restarts the whole window rather than resuming the last committed batch.

**B3 — Push/webhooks: none.** Everything is poll-driven: `Connector.RefreshFreq` / `PruneFreq` (`internal/entity/connector.go:32-33`) drive `time.AfterFunc` timers and NATS wake-ups. NATS/JetStream is internal task transport, not source push. No provider webhook receivers exist.

**B4 — Reconciliation: yes, two kinds.** (a) Startup recovery — `SyncTaskService.RecoverRunning` + `ListScheduledTasks` re-arm tasks orphaned by a process exit (README, "Startup recovery"). (b) PRUNE is a genuine full-snapshot reconciliation pass, with an explicit correctness rule: *"`OpenPrune` must return the complete slim snapshot of the current source. It is not an incremental interface; returning only the IDs changed in this run would mistakenly delete historical documents."*

**B5 — Deletion at source: detected by PRUNE only, opt-in, and unsupported by some connectors.** Connectors may return `connector.ErrPruneUnsupported`, in which case `PruneRunner` completes as a no-op and deletes nothing.

### C. HISTORY

**Location history: none for synced documents.** No prior-path or prior-name column on `document`; `updateSyncDocument` simply overwrites `name`, `size`, `type`, `suffix`, `source_type` in place (`sync_document.go:139-150`).

**Version history: exists, but on a different, manual code path.** RAGFlow has a genuinely git-like model — `file_commit` (with `parent_id`, `tree_state`) and `file_commit_item` carrying `operation` (`add|modify|delete|rename`), `old_hash/new_hash`, `old_location/new_location`, `old_name/new_name`, plus a `VersionEntry` type for per-file history (`internal/entity/file_commit.go:20-130`). **But it is user-triggered on workspace folders only** — `POST /api/v1/folders/:folder_id/commits`, `GET .../commits/diff`, `GET .../changes` (`internal/router/router.go:461-480`) — and nothing in the sync path calls it: `internal/service/document/sync_document.go` never touches `FileCommit`. Synced documents get no commits, no diffs, no rename records.

**Tombstones: none.** Hard delete via `DeleteDocument`, as covered in A5.

### D. ARCHITECTURE

**D1 — Derived work is tied to the document row, not to a content hash.** Chunks are addressed by `(tenantID, kbID, docID)` — `deleteSourceChunks(ctx, tenantID, doc.KbID, doc.ID)` (`document_parse.go:114`) — and `content_hash` is a single scalar on that row used purely as a change-detection flag. There is no cache keyed by content hash, so no reuse across paths, connectors, or knowledge bases (see A6). **This is the sharpest architectural difference from our thesis, and it is the one they have not built.**

**D2 — Enrichment is pluggable, and well beyond what most competitors ship.** A DSL-driven ingestion pipeline (`internal/ingestion/pipeline/pipeline.go`, `pipeline_params.go:ResolveComponentParamsDefaults`) with per-document `pipeline_id` and `parser_config` on the document row, plus the `deepdoc` layout/OCR stack.

**D3 — Adding a connector is cheap and extremely well documented.** README's checklist: implement `Validate / OpenSync / OpenPrune`, optionally `Fetcher` (lazy download) and `SettingValidator` (test-connection), register in `builtin.go`, add a test. Roughly a single 500–1000 line Go file. Community PRs are landing at a high rate (Obsidian #18258, Trino #15602, Axero #15541, Highspot #15557, Alfresco #15539, Feishu/Lark #15645).

**D4 — Vector/doc store swappable: yes.** `rag/utils/{es_conn,infinity_conn,opensearch_conn,gaussdb_conn,ob_conn,serenedb_conn}.py` behind a `DocEngine` abstraction (`ChunkStoreExists`, `deleteSourceChunks` on the Go side), plus MinIO/S3/OSS/GCS/Azure blob backends.

### E. PRACTICALITIES

- **License: Apache-2.0, clean.** `LICENSE` is the verbatim Apache 2.0 text with no Commons Clause and no commercial-use rider (`head -5 LICENSE`; the only `commercial` match is line 162, boilerplate "other commercial damages"). GitHub confirms `Apache-2.0`. **The relicensing concern in the brief does not hold — this is the most permissively-licensed product in this group.**
- **Health: excellent, arguably the healthiest RAG project on GitHub.** 88,987 stars, 10,455 forks, latest release `v0.27.0` on 2026-08-19 (two days ago), last commit today (2026-08-21T12:51Z), 1,778 open issues.
- **Provider coverage:** 27 Go connectors registered (`builtin.go`) — confluence, rss, bitbucket, dropbox, github, gitlab, gmail, google-drive, google_cloud_storage, r2, dingtalk_ai_table, imap, jira, outlook, notion, rest_api, moodle, mysql, postgresql, slack, sharepoint, discord, webdav — plus 36 Python connectors in `common/data_source/` covering onedrive, azure_blob, box, seafile, salesforce, asana, zendesk, teams, airtable, bigquery, rdbms.
- **Production-scale evidence:** dedicated syncer binary with 5 task workers × 400 job workers by default, NATS/JetStream delivery with claim/heartbeat/ack, exponential per-document and per-task retry, per-`(connector, kb)` mutex. This is production plumbing, not a demo.

### F. ISSUE EVIDENCE (their users hitting our thesis)

- **#13708 — [Feature Request]: Add support for capturing deleted files during delta sync for data sources** (open) — the strongest single quote in this group: *"RAGFlow's current data source sync (introduced in v0.22.0) only detects **new files**... **Modified files**: If an existing document in the source (e.g., S3, Google Drive, OneDrive) is updated, RAGFlow does not detect the change and does not re-ingest the file. The knowledge base silently serves stale content."* and *"Without full delta sync, the knowledge base drifts from the source of truth and delivers incorrect answers based on superseded documents — which is a critical failure mode for this use case."* The reporter's proposed fix is literally our design: *"Maintain a per-data-source manifest (list of file IDs + timestamps/hashes) to efficiently compute the diff without downloading all files on every cycle."* https://github.com/infiniflow/ragflow/issues/13708
- **#18116 — [Bug]: "Existing document id collision with another knowledge base" in Data Source Sync** (open, v0.25.1) — *"When syncing documents via the built-in 'Link Data Source' feature, a large number of documents fail with: `{doc_name}: Existing document id collision with another knowledge base; skipping update.`"* Repro: two KBs linked to the same data source. This is the direct consequence of the legacy `Hash128(connectorID + ":" + sourceID)` scheme, and the reason the dual legacy/new resolver exists. Fix PR **#18244** ("Fix: cross-KB document id collision in data source sync (#18116)") is still **open**. https://github.com/infiniflow/ragflow/issues/18116 · https://github.com/infiniflow/ragflow/pull/18244
- **#16665 — [Bug]: Duplicate files may occur during Confluence data source file synchronization** (open, v0.26.1) — *"For pages with attachments or images, two files are synced—one using the original attachment name and the other containing the complete file path."* A path-vs-name identity bug producing duplicate documents. https://github.com/infiniflow/ragflow/issues/16665
- **#14628 — [Feature Request]: Improve incremental data ingestion for s3 similar connector** (open) — *"Introducing content based by passing for incremental ingestion using fingerprint/ETag."* i.e. content-hash-based skip is still being asked for on the blob connectors. https://github.com/infiniflow/ragflow/issues/14628
- **#11460 / #11468** — deleted-files-at-source not removed from the index; PR #11468 "support when re index will delete the files not in remote" is the origin of today's opt-in PRUNE.
- **#10098 — [Bug]: a file move to other directory in file management, this file can not preview** (open) — internal move breaks the stored `location`. **PR #18590** "propagate file rename to all linked knowledgebase documents" shows rename propagation was, until recently, simply missing.
- **#17265 — connector OAuth credentials stored in plaintext in the database** (open) — unrelated to our thesis but relevant if anyone is comparing production-readiness.

### Where RAGFlow is BETTER than our thesis / makes us redundant — honestly

1. **They already solved A1 the way we claim to.** `Hash128(kb_id : connector_id : source_id)` is durable, path-free, filename-free, and provider-id-based. Our "durable identity" pitch is **not** a differentiator against RAGFlow's connector path — it is table stakes there, and it is documented as an invariant enforced at the connector boundary.
2. **Dropbox and SharePoint are already rename-immune** (content-hash fingerprints, whether by design or by fallback). Our rename demo does not embarrass them on those two providers.
3. **Deterministic ids give them a partial delete→restore win we should not overclaim against:** restoring a file at source re-derives the identical document id, so metadata/links keyed by doc id survive. They lose the chunks; they do not lose the identity.
4. **Their connector SDK is better than what we would likely ship** — `Fetcher` for lazy download, `SettingValidator` for test-connection, `ErrPruneUnsupported`, fixed-window + resumable-checkpoint contract, and a 600-line developer guide with explicit correctness warnings. 27 connectors and a steady stream of community PRs. Provider coverage is not a fight we win.
5. **Apache-2.0, 89k stars, released two days ago.** There is no licensing or abandonment wedge here.

### Where we still have real, defensible ground

1. **D1 is genuinely unbuilt.** Derived work is keyed to `(kb_id, connector_id, source_id)`, so the same bytes are chunked and embedded once per knowledge base and once per connector. A content-hash-keyed derived-work cache is a concrete capability they do not have and #14628 shows users asking in that direction.
2. **Google Drive — their flagship connector — re-embeds on pure rename**, because `fingerprint()` hashes `name` and `modified_time` alongside `md5`. This is a demonstrable, citable, one-file bug-shaped gap (`google_drive.go:1095`), and the fix is not trivial for them: dropping `name` from the fingerprint would also stop propagating renames into `document.name`, which is exactly the behaviour PR #18590 was added to provide.
3. **No location history, no version history, and no tombstones on the sync path.** The git-like `file_commit` machinery exists and is good — but it is manual, folder-scoped, and never invoked by the syncer. "Where did this document live before, and what did it used to be called" is unanswerable in RAGFlow today.
4. **Delete at source is destructive and opt-in.** No tombstone means restore costs a full re-parse, and with `sync_deleted_files` off (the default) deleted documents stay searchable indefinitely (#11460, #13708).
5. **SharePoint (and Dropbox) download every file on every sync cycle** to compute the hash. A metadata-first identity + hash-cache design saves real bandwidth and API quota at enterprise scale.
6. **Intra-run checkpoints default to memory** (`syncer.go:79`) — durable resume is conditional on the deployed MQ implementing the interface.

**Verdict:** RAGFlow has independently built most of our identity thesis for connector-sourced documents (provider-id-derived durable ids, fingerprint skip, full-snapshot prune) and ships 27 connectors under Apache-2.0 with a two-day-old release — but it keys derived work to the document row rather than to content, keeps no location/version history or tombstones for synced files, and its own flagship Google Drive connector still re-embeds on a pure rename.
**Threat to us: high** — not because it makes us redundant, but because "durable path-independent document identity" alone is no longer a differentiator against RAGFlow. Our remaining wedge is narrower and must be restated as: content-hash-keyed derived-work reuse across knowledge bases/connectors/providers, plus location and version history with tombstones instead of hard deletes.

---

## txtai (neuml/txtai)

**SCREEN: fails — it is an embeddings library, and its only "cloud sync" syncs the
index, not the sources.** The `txtai/cloud/` module's own docstring is explicit:
*"Base class for cloud providers. Cloud providers sync content between local and remote
storage"* (`src/python/txtai/cloud/base.py`) — it pushes and pulls the *index archive*
(via `ArchiveFactory`) to object storage / the HF Hub for persistence, not documents from
a provider. Grep across `src/python/txtai` finds no Dropbox, SharePoint, OneDrive or
Google Drive code, and there is no scheduler, cursor, or delta token anywhere.

**Identity is entirely the caller's problem — which is the honest, correct answer for a
library.** `Embeddings.index/upsert` take *"iterable of (id, data, tags), (id, data) or
data"* (`src/python/txtai/embeddings/base.py:103,155`). `upsert` updates existing rows in
place by that caller-supplied id; `delete(ids)` removes them. So A1–A6 are all "whatever
you pass in": if we pass our durable `document_id`, txtai preserves it across renames and
moves for free — and it will not re-embed content we do not re-submit, because it never
looks at the source. No history, no tombstones, no content-hash cache of its own.

12.9k stars, **Apache-2.0**, 36 contributors, v9.12.0 released 2026-07-30, pushed
2026-08-19. Very healthy, single-maintainer-led, exceptionally stable API across nine
major versions.

**Verdict:** not a competitor in any sense. **Threat to us: none.**

**As our Layer 3/4 component: strong second choice.** Pros: Apache-2.0; genuinely
embeddable (`pip install txtai`, no service to run); caller-owned ids that compose
perfectly with our identity engine; a workflow/pipeline system for enrichment; SQL-ish
filtering; graph and sparse/hybrid built in; `checkpoint=` for resumable indexing.
Cons: it owns its own storage layer (SQLite + Faiss/HNSW by default), so "vector store
swappable" is true but shallower than Haystack's — you adopt txtai's index format rather
than pointing it at ours. Dependency weight is moderate (torch + transformers).

---

## Haystack (deepset-ai/haystack)

**SCREEN: fails — no incremental sync with external storage.** Core ships exactly one
fetcher, `haystack/components/fetchers/link_content.py`, and a directory of stateless
converters (`components/converters/`: pdf, docx, pptx, xlsx, csv, html, md, msg, json).
The out-of-core integration repo does have **`microsoft_sharepoint`** and
**`google_drive`** packages — but each contains only `components/fetchers` and
`components/retrievers`
(`integrations/google_drive/src/haystack_integrations/components/fetchers/google_drive/fetcher.py`),
i.e. stateless pipeline components with no persisted cursor, no scheduler, and no
deletion detection. A Haystack pipeline is a function you run; it holds no sync state.

26.3k stars, **Apache-2.0**, 415 contributors, **v3.0.0** released 2026-07-20, pushed
2026-08-21. The healthiest framework in this list.

### Identity — worth recording, because Haystack's id is *derived*, and derived wrongly for us

`haystack/dataclasses/document.py`, `_create_id`:

```python
def _create_id(self) -> str:
    """Creates a hash of the given content that acts as the document's ID."""
    text = self.content or None
    dataframe = None
    blob = self.blob.data if self.blob is not None else None
    mime_type = self.blob.mime_type if self.blob is not None else None
    # Sort keys so meta order doesn't affect the ID. Keep "{}" for empty meta so existing IDs stay stable.
    meta = json.dumps(self.meta, sort_keys=True, default=str) if self.meta else "{}"
    ...
    data = f"{text}{dataframe}{blob!r}{mime_type}{meta}{embedding}{sparse_embedding}"
    return hashlib.sha256(data.encode("utf-8")).hexdigest()
```

This is the closest thing in the sweep to a content-addressed document id — and **`meta`
is inside the hash.** Every file-based converter puts the path into meta:
`bs.meta["file_path"] = str(source)` (`haystack/components/converters/utils.py:54`),
merged into the document's metadata by each converter
(`components/converters/pypdf.py:281`).

- **A1 — content-derived, but path-poisoned.** The id is stable for identical
  content + identical meta, and *only* then.
- **A2 RENAME — new id, and a new row.** `file_path` in meta changes → sha256 changes →
  `DocumentWriter` sees an unseen id. Under `DuplicatePolicy.OVERWRITE` the old chunks
  are not overwritten (different key) — they are **orphaned**, and the new ones are
  embedded from scratch. Nothing in the framework can tell you the two are the same file.
- **A3 MOVE — passes by accident, on newer converters.** `store_full_path: bool = False`
  is now the default (`components/converters/pypdf.py:85`) and when false only the
  basename is kept (`merged_metadata["file_path"] = os.path.basename(file_path)`,
  line 282). So a move keeps the id and a rename breaks it — the exact inverse of what a
  filesystem-aware system should do, and dependent on a per-converter flag.
- **A4 FOLDER RENAME — passes only because paths were truncated to basenames**, i.e. for
  the wrong reason, and it also means two same-named files in different folders now
  collide.
- **A5 DELETE→RESTORE — no tombstone concept.** `document_store.delete_documents(ids)`
  is a hard delete; re-adding identical bytes with identical meta regenerates the same
  id, which is a real (if accidental) restore-friendly property.
- **A6 DUPLICATE — this is Haystack's genuine strength.** Identical content + meta ⇒
  identical id ⇒ `DuplicatePolicy.SKIP` returns without writing
  (`haystack/document_stores/types/policy.py`: `NONE / SKIP / OVERWRITE / FAIL`). Two
  paths, however, mean two metas, so the reuse evaporates the moment path is in meta.

B, C: not applicable — no sync, no cursors, no history, no tombstones.

D1: derived work is the `Document` row itself (embedding is a field on it), keyed by that
content+meta hash. D2: enrichment is *maximally* pluggable — the component/pipeline model
is the best in this list. D4: ~20 document stores (pgvector, Qdrant, Weaviate, Chroma,
OpenSearch, Elasticsearch, Milvus-via-community, Pinecone, MongoDB Atlas, Astra, Vespa,
Valkey, Snowflake, Oracle, MariaDB…).

**Verdict:** not a competitor. Its one identity idea — a content-derived id — is the
right instinct implemented at the wrong altitude: it hashes presentation metadata
together with content, so path leaks into identity and the framework has no way to know
a file moved.

**Threat to us: none.**

**As our Layer 3/4 component: the best candidate in this sweep.** Apache-2.0, 415
contributors, a v3.0.0 two months ago, ~20 swappable document stores, and a component
model that maps cleanly onto our processor DAG. Critically, `Document.id` is
**writable** — `self.id = self.id or self._create_id()` means we pass
`id=<our content-object hash>` and Haystack never invokes its own derivation, so our
identity engine stays authoritative and `DuplicatePolicy.SKIP` becomes exactly the
content-hash reuse gate we want. The risks are dependency weight and the fact that
Haystack 2.x→3.0 was a breaking rewrite, so pin hard and keep the adapter thin.

---
## Cognita (truefoundry/cognita)

**SCREEN:** PASSES (barely). It has a real `DataIngestionMode.INCREMENTAL` path (`backend/types.py:28`) and a `BaseDataLoader.load_incremental_data()` abstraction (`backend/modules/dataloaders/loader.py`) that diffs against a `previous_snapshot: Dict[fqn -> hash]`. But note up front: **the repo is ARCHIVED** — `gh api repos/truefoundry/cognita` returns `"archived": true`, last push `2026-03-13`, and README line 1 says "This project is no longer actively maintained."

### A. IDENTITY

**A1. No durable id. Identity is literally the path.**
`backend/types.py:63-65`:
```python
@property
def data_point_fqn(self) -> str:
    return f"{FQN_SEPARATOR}".join([self.data_source_fqn, self.data_point_uri])
```
and `data_point_uri` for the filesystem loader is the relative path — `backend/modules/dataloaders/local_dir_loader.py:60`: `rel_path = os.path.relpath(full_path, dest_dir)`. There is no uuid, no provider file id, no content hash used as identity. The fqn is stamped into every chunk as vector-store metadata (`enrich_chunk_with_data_point_metadata`, `backend/indexer/indexer.py`, key `DATA_POINT_FQN_METADATA_KEY`). There is no document table at all — `backend/database/schema.prisma` has only `DataSource`, `Collection`, `IngestionRuns`, `RagApps`. **Per-document state lives nowhere but the vector store's chunk payloads.**

**A2. RENAME TEST — fails hard.** Rename `a/report.pdf` -> `a/report-final.pdf`: `rel_path` changes, so `data_point_fqn` changes, so `previous_snapshot.get(fqn)` misses (`local_dir_loader.py:74-79`), so the file is parsed and re-embedded from scratch. The old chunks are *not* deleted in INCREMENTAL mode — `upsert_documents` only deletes records matching the *incoming* fqns (`backend/modules/vector_db/qdrant.py:126-136`, `_get_records_to_be_upserted(data_point_fqns=...)`). Result: **full re-embed AND a duplicate orphaned copy of the old document still answering queries.**

**A3. MOVE TEST — same failure**, identical mechanism (rel_path is the whole identity).

**A4. FOLDER-RENAME TEST — worst case.** Renaming one parent folder changes `rel_path` for every descendant, so the *entire subtree* is re-parsed and re-embedded, and the entire old subtree's vectors are left orphaned in the collection. Nothing in the code has any notion of a folder entity.

**A5. DELETE→RESTORE — no tombstones, and deletion at source is only handled by a destroy-and-rebuild.** In `sync_data_source_to_collection` (`backend/indexer/indexer.py`), stale vectors are removed *only* in FULL mode, and the removal is indiscriminate: it snapshots `existing_data_point_vectors` before the run and then deletes all of them afterwards. In INCREMENTAL mode there is **no deletion detection whatsoever** — a file deleted at source keeps answering queries forever. Restore gets a new fqn only if the path differs; there is no id to resurrect.

**A6. DUPLICATE TEST — no reuse.** Identity is `data_source_fqn::path`, so the same bytes at two paths, or in two data sources, are two independent embed jobs. The only cache in the ingest path is `parser_cache` (`indexer.py`, `get_parser_for_extension_with_cache`) — that caches *parser objects by file extension*, not derived work by content.

**Bonus, worse than path-identity: the change-detection hashes are not content hashes.**
- Local dir: `data_point_hash=str(os.lstat(full_path))` (`local_dir_loader.py:67`). That is the stringified stat struct — it includes st_ino, st_mtime, st_ctime, st_atime. `touch`, a `shutil.copytree` into a fresh temp dir (which this loader does on *every* run, line 49), or any inode change flips the hash. Since dest_dir is a new `tempfile.TemporaryDirectory()` each run (`indexer.py`, `_sync_data_source_to_collection`), st_ino and st_ctime are new every single run, so **INCREMENTAL mode for the local loader appears to re-embed everything every run regardless.**
- TrueFoundry blob loader: `data_point_hash=f"{os.path.getsize(full_path)}:{dataset.updated_at}"` (`truefoundry_loader.py:90`) — `updated_at` is a property of the whole *data directory*, not the file. So changing one file bumps `updated_at` and therefore **re-embeds every file in the data directory.**
- Web loader is the only one using real content: `data_point_hash=content_hash` (`web_loader.py:137`).

### B. SYNC
- **B1.** Three loaders only: `local_dir_loader.py`, `truefoundry_loader.py` (TrueFoundry blob data-dir), `web_loader.py`. **No Dropbox, no SharePoint, no OneDrive, no Google Drive, no S3.** "Incremental" means a full re-crawl of the source with a per-file hash compare — the local loader still `shutil.copytree`s the entire tree first (`local_dir_loader.py:49`) and `os.walk`s all of it.
- **B2. No persisted cursor or delta token anywhere.** The `previous_snapshot` is reconstructed on every run by scanning the vector store: `VECTOR_STORE_CLIENT.list_data_point_vectors(collection_name, data_source_fqn)` then `get_data_point_fqn_to_hash_map()` (`indexer.py`). The vector DB *is* the sync state store. `schema.prisma` has no cursor column.
- **B3.** No webhooks/push. Ingestion is triggered by the `POST /ingest` API (`ingest_data`) or a TrueFoundry batch job (`trigger_job`).
- **B4.** The only reconciliation is FULL mode's "delete everything that existed before the run", which is a rebuild, not a diff.
- **B5.** Deletion at source is undetectable in INCREMENTAL mode (see A5).

### C. HISTORY
None. No location history, no version history, no tombstones, no `deleted_at`. `schema.prisma` has four tables and none of them is per-document. The only history is `IngestionRuns` (run status + errors), which is job telemetry, not document lineage.

### D. ARCHITECTURE
- **D1. Derived work is keyed by `data_point_fqn` (path), not content hash**, and it lives in the vector store payload. Change the path and the derived work is unreachable — the *worst* of both worlds versus our thesis, since there is not even a document row to delete.
- **D2.** Parsing is pluggable and quite clean: `PARSER_REGISTRY` + `register_parser`, with `unstructured_io`, `audio_parser`, `video_parser`, `multi_modal_parser`. No summarization/enrichment stage.
- **D3.** New connector cost is genuinely low and is the one thing Cognita gets right structurally: implement one async generator method, `load_filtered_data(data_source, dest_dir, previous_snapshot, batch_size, data_ingestion_mode)`, and call `register_dataloader`. **The loader needs no DB access** — the framework hands it `previous_snapshot` and consumes an async batch iterator. That is a good interface shape worth copying. Its flaw is that the interface makes the loader responsible for inventing its own `data_point_hash`, which is exactly why two of three loaders invented broken ones.
- **D4.** Vector store swappable: `backend/modules/vector_db/` has `qdrant`, `milvus`, `weaviate`, `singlestore`, `mongo` behind `base.py`.

### E. PRACTICALITIES
Apache-2.0. 4,416 stars, 392 forks, 24 contributors, 22 open issues. **Archived / unmaintained; no GitHub releases ever published** (`gh api repos/truefoundry/cognita/releases/latest` -> 404). Last commit 2026-03-13. Provider coverage: local dir, TrueFoundry blob, web URL. Production-scale evidence: none beyond TrueFoundry's own hosted demo.

### F. ISSUES
GitHub issue search returned nothing on rename/reindex/re-embed/orphan (queries partly cut off by API rate limiting, but the repo has only 22 open issues total and is archived). No user complaints to quote — the project died before enough people ran it against a mutating source for this class of bug to surface.

### Where Cognita is better than us
The `BaseDataLoader` contract (one method, no DB access, async batched yield, framework-supplied snapshot) is a smaller and cleaner connector surface than most, and worth borrowing. Its parser registry is also tidy.

**Verdict:** Archived, path-as-identity, no document table, no tombstones, no cursor, no cloud-provider connectors, and change detection built on `os.lstat()` strings and directory-level `updated_at` timestamps that force full re-embeds. It is a textbook illustration of the problem we claim to solve rather than a competitor.
**Threat to us:** none — archived March 2026, and its identity model is path-based with no durable id anywhere in the schema.

---

## Khoj (khoj-ai/khoj)

**SCREEN:** PASSES, but with a narrow provider set. Khoj does re-crawl live external sources on a schedule — GitHub and Notion are re-pulled every 22-25h (`src/khoj/configure.py:417`: `@schedule.repeat(schedule.every(22).to(25).hours)` -> `update_content_index_regularly` -> `configure_content`), and the Electron desktop client watches local folders and pushes deltas (`src/interface/desktop/main.js:193-260`). **There is no Dropbox, SharePoint, OneDrive, or Google Drive connector at all** — `grep -rni "dropbox\|sharepoint\|onedrive\|google.drive\|boto3"` across `src/` returns only `src/khoj/routers/storage.py` (S3 for user image uploads, not ingestion).

### A. IDENTITY

**A1. No durable document id. Identity is `md5(path + "\n" + chunk_text)`.**
The chunk row is `Entry` (`src/khoj/database/models/__init__.py:768`). Its dedup key is `hashed_value`, computed as:
```python
def hash_func(key: str) -> Callable:
    return lambda entry: hashlib.md5(bytes(getattr(entry, key), encoding="utf-8")).hexdigest()
```
(`src/khoj/processor/content/text_to_entries.py:36-37`), called with `key="compiled"` (`update_embeddings(..., key="compiled")`).

**And `compiled` has the file path baked into it.** This is the decisive finding:
- markdown (`markdown_to_entries.py:174-175`): `prefix = f"# {entry_filename}\n#" if heading else f"# {entry_filename}\n"`; `compiled_entry = f"{prefix}{parsed_entry}"`
- plaintext (`plaintext_to_entries.py:110`): `compiled=f"{entry_filename}\n{parsed_entry}"`
- pdf (`pdf_to_entries.py:79-80`): `heading = f"{entry_filename}\n"`; `compiled_entry = f"{heading}{parsed_entry}"`

`entry_filename` is the full path the client sent. So the path is (a) inside the dedup hash and (b) inside the text that gets embedded (`data_to_embed = [getattr(entry, key) for entry in entries_to_process]`, `text_to_entries.py:180`). **Path is not merely the identity — it is part of the vector.**

There *is* a `corpus_id = models.UUIDField(default=uuid.uuid4, editable=False)` on `Entry` (models line 797). It is not durable: it is minted fresh at parse time in `split_entries_by_max_tokens` (`text_to_entries.py:80`: `corpus_id = uuid.uuid4()`) on every ingest run, purely to group the chunks of one file within one run. It is never looked up, never matched against existing rows, and never used to preserve identity.

**A2. RENAME TEST — 100% re-embed of every chunk, guaranteed.** Trace:
1. Client: `lastSync` is a list of `{path, datetime}` keyed on absolute path (`main.js:253-256`). The new path `a/y.md` has no `lastSync` entry, so `stats.mtime.toISOString() < undefined` evaluates false and the skip is not taken (`main.js:199`) -> file is pushed.
2. Client also pushes an **empty blob** for the old path, since `a/x.md` is in `lastSync` but no longer on disk (`main.js:224-229`) — Khoj's delete signal.
3. Server: every chunk's `compiled` is now `"a/y.md\n..."` instead of `"a/x.md\n..."`, so every `hashed_value` is different, so `hashes_for_file - existing_entry_hashes` is the whole set (`text_to_entries.py:169-175`), so **every chunk is re-embedded**. The old rows are hard-deleted by `EntryAdapters.delete_entry_by_file` (`adapters/__init__.py:1962-1964`).

Note the contrast that makes this sharper: Khoj *is* resilient to a `touch` — mtime changes so the client re-uploads, but the server-side content hash matches and nothing is re-embedded. The re-embed on rename is caused specifically and only by prepending the path to the hashed/embedded text.

**A3. MOVE TEST — identical failure.** `entry_filename` is the full path, so a move changes the prefix exactly as a rename does.

**A4. FOLDER-RENAME TEST — re-embeds the entire subtree.** Every descendant's `entry_filename` prefix changes, and every descendant's old path emits an empty-blob delete. There is no folder entity anywhere in the schema; nothing amortizes a parent rename across children.

**A5. DELETE→RESTORE — hard deletes throughout, no tombstones.** `Entry.objects.filter(...).delete()` in `delete_entry_by_file` (adapters:1963), `delete_entry_by_hash` (adapters:2011), `delete_all_entries` (adapters:1981-1989, batched hard delete), `FileObjectAdapters.delete_file_object_by_name` (adapters:1873). `grep -rni "tombstone\|deleted_at\|soft.delete\|is_deleted"` over `src/` returns **nothing**. Restore = full re-parse and re-embed from zero; there is no id to resurrect.

**A6. DUPLICATE TEST — reuse is impossible by construction.** The existing-hash lookup is deliberately *not* scoped to a file — `DbEntry.objects.filter(user=user, hashed_value__in=hashes_for_file, file_type=file_type)` (`text_to_entries.py:171-173`) — so the architecture is one step away from cross-file content reuse. But because `compiled` embeds the path, two copies of identical bytes at two paths can never produce the same hash, so the cross-file lookup can never hit. Same bytes in `~/notes/x.md` and `~/archive/x.md` = two full embed jobs. Same file in a synced GitHub repo and on local disk = two more (different `file_source`, different path prefix).

### B. SYNC
- **B1. Full re-crawl for both server-side connectors.**
  - GitHub (`github_to_entries.py:116-175`): fetches `{repo_url}/git/trees/{branch}?recursive=true`, then calls `get_file_contents(item["url"])` for **every** markdown, org, and text/code blob in the tree, every run. No ETag / `If-None-Match`, no commit-sha comparison, no `since` parameter. `grep -n "sha\|etag\|since\|cursor"` on that file finds no delta mechanism.
  - Notion (`notion_to_entries.py:88-113`): POSTs `api.notion.com/v1/search` in a `while True` loop and re-fetches full block content for every page. The `start_cursor` at line 98 is **within-run pagination only** — it comes from the same response's `next_cursor` and is discarded when the loop ends. No `last_edited_time` filter.
  - **Dropbox / SharePoint / OneDrive / Google Drive: not present.**
- **B2. No server-side cursor is persisted for any connector.** `GithubConfig` (models:380) and `NotionConfig` (models:375) store credentials and repo lists only; there is no cursor/etag/watermark column. The only sync state in the whole system is client-side: `store.set('lastSync', ...)` in the Electron `electron-store` (`main.js:256`), a per-path mtime list. It is not in the server DB, so it dies with a client reinstall or a second machine.
- **B3.** No webhooks/push. Both connectors are pull-on-timer.
- **B4.** The closest thing to reconciliation is per-file: for each file present in the current run, delete DB hashes not in the current set (`text_to_entries.py:250-254`). Files absent from the run entirely are never reconciled server-side — deletion depends on the client volunteering an empty blob.
- **B5.** Deletion at source is detected only by the client's `lastSync` diff pushing an empty blob (`main.js:224-229`), or an explicit `DELETE /api/content/file`. A GitHub file deleted upstream leaves its Entries orphaned, since the server-side path only ever adds and only prunes within files it saw.

### C. HISTORY
None. No location history, no version history, no tombstones. `Entry` has `file_path`/`file_name` as mutable current-state columns only. `FileObject` (models:760) stores the current full text keyed by `file_name` (path again) and is hard-deleted on rename. `EntryDates` is a date-extraction index for query filtering, not lineage.

### D. ARCHITECTURE
- **D1. Derived work is a column on the chunk row** (`embeddings = VectorField(...)` on `Entry`, models:787), keyed by `md5(path+text)`. Delete the row and the embedding is gone. This is the exact failure mode our thesis targets, with the added twist that the path is inside the vector so the old embedding would be *wrong* to reuse anyway.
- **D2.** Content processors are pluggable-ish: `src/khoj/processor/content/{markdown,org_mode,pdf,docx,plaintext,images,github,notion}` all subclass `TextToEntries` and implement `process()`. But there is no registry — `configure_content` in `routers/api_content.py` dispatches with hardcoded branches per type. No summarization/enrichment stage.
- **D3. Adding a connector is cheap but the connector owns the whole diff.** You subclass `TextToEntries`, implement `process(files, user, regenerate) -> (added, deleted)`, and call `self.update_entries_with_ids(...)`. **The connector gets full DB access** (it is handed the `KhojUser` and calls the adapters directly), and it must construct `compiled` itself — which is precisely why all three text processors independently made the same path-in-hash mistake.
- **D4. Vector store is NOT swappable.** Hard-wired to Postgres + pgvector: `from pgvector.django import VectorField` (`models/__init__.py:14`), a `VectorExtension` migration (`migrations/0003_vector_extension.py`), and search done with Django ORM distance operators. No abstraction layer, no alternative backend.
- Side observation: the existing-hash lookup does not filter on `search_model` even though `Entry.search_model` is a FK (models:798). Changing the configured embedding model does not invalidate existing hashes, so old vectors from a different model silently coexist unless the user forces `regenerate` (`PUT /api/content` -> `indexer(..., regenerate=True)` -> `delete_all_entries`).

### E. PRACTICALITIES
**AGPL-3.0** — a hard copyleft blocker for anyone embedding it in a closed product, and a meaningful differentiator if `kb` is permissive. 36,626 stars, 2,397 forks, 73 contributors, 135 open issues. Healthy: last commit 2026-08-02. Latest GitHub release is `2.0.0-beta.28` (2026-03-26) — the shipped line has been in beta for months. Providers: local files via desktop/Obsidian/Emacs clients, GitHub, Notion. Production evidence: khoj.dev is a real hosted multi-tenant SaaS (there is Stripe subscription code in `routers/api_subscription.py` and per-tier ingest quotas via `ApiIndexedDataLimiter` in `api_content.py:85-95`), so it runs at real scale — but as a personal-assistant product, not an enterprise document platform.

### F. ISSUES
Searched `repo:khoj-ai/khoj` for rename, re-index, duplicate files, re-embed, resync, sync slow. **No user complaint about re-embedding on rename or move exists.** The closest hits are unrelated (#1244 is a DB model rename, #1235 is folder excludes for Obsidian). The most relevant is PR #1189 "Content sync enhancement" (closed unmerged, https://github.com/khoj-ai/khoj/pull/1189), whose author notes syncing "can sometimes be considerably slow and might worry the user" for large vaults — a symptom, but he attributes it to a 1000-file batching bug, not to identity.

Honest read on F: the absence of complaints is weak counter-evidence for our thesis in *this* market. Khoj's users sync personal note vaults where paths are fairly stable and re-embedding runs on a local model, so the cost of a rename is a slow overnight reindex nobody attributes to renaming. The pain we are selling against is enterprise-shaped (paid embedding APIs, SharePoint reorganizations, LLM summaries), not personal-notes-shaped.

### Where Khoj is better than us / honest concessions
- Khoj's **chunk-level** content hashing is finer-grained than document-level caching: edit one paragraph of a 200-page document and only the affected chunks are re-embedded (`hashes_for_file - existing_entry_hashes`). If our design caches derived work per *document* content hash, a one-character edit invalidates everything. That is a real advantage over us and worth stealing.
- The cross-file hash lookup (`hashed_value__in=...` with no path filter) shows the *intent* to share derived work across files. They just poisoned it with the path prefix. Fix that one line and Khoj gets most of A6 and A2 for free — which means our moat here is a design decision, not deep engineering.
- Prepending the filename to the embedded text is a legitimate, deliberate retrieval-quality choice ("Append base filename to compiled entry for context to model" appears as a comment in all three processors). Anyone arguing our position must answer this: if you exclude the path from the embedding to make identity durable, you lose filename signal at retrieval time. Our answer needs to be that path goes in a metadata field, not the embedded string.

**Verdict:** Real scheduled re-crawl and genuine chunk-level content hashing, but identity is `md5(path + chunk_text)` with the path literally inside the embedded vector, so any rename or move re-embeds 100% of a file's chunks and a folder rename re-embeds the subtree; no durable id, no tombstones, no history, no cursor in the DB, and no Dropbox/SharePoint/Drive connector.
**Threat to us:** low — it validates our problem statement rather than solving it, is AGPL, is pgvector-only, and has no enterprise cloud-storage connectors. The chunk-level hashing granularity is the one idea we should adopt.

---

## Dify (langgenius/dify)

**SCREEN:** PASSES, but only barely and only for two source types. Dify has a real re-crawl-and-diff path for Notion (`api/tasks/document_indexing_sync_task.py`, which fetches the live `last_edited_time` and compares it to the stored one) and an unconditional re-crawl for website sources (`api/tasks/sync_website_document_indexing_task.py`). Everything else is one-shot: `Document.DATA_SOURCES = ["upload_file", "notion_import", "website_crawl"]` (`api/models/dataset.py:614`), and uploaded files have no sync concept at all. **Critically, sync is never automatic** — `document_indexing_sync_task` is called only from `api/controllers/console/datasets/data_source.py:433` and `:455` (user-initiated endpoints), and `grep "beat_schedule\|crontab"` over `api/extensions/ext_celery.py` shows no scheduled sync entry among the 15+ beat tasks. Dify is fundamentally a click-to-sync system.

### A. IDENTITY

**A1. Yes — a durable uuid, and this is the one area where Dify genuinely matches our thesis.**
`Document.id = mapped_column(StringUUID, nullable=False, default=lambda: str(uuid4()))` (`api/models/dataset.py:549`). The external identity is a provider-native id stored in a JSON blob, `Document.data_source_info` (`dataset.py:555`), read via `data_source_info_dict`. For Notion it holds `{notion_page_id, notion_workspace_id, type, last_edited_time, credential_id}` (destructured in `document_indexing_sync_task.py`). For uploads it holds `{upload_file_id}` (`dataset_service.py:1986`).

So for Notion, **identity is the Notion page id, not the page title or path** — a Notion page rename does not create a new Document row. That is the correct design and it is a real overlap with us.

The caveat: `data_source_info` is an unindexed JSON/LongText blob, not a column. There is no unique constraint on `(dataset_id, external_id)`, no index on it, and `document_metadata_idx` covers only `doc_metadata`. Duplicate-detection or "find the document for this provider id" is not something the schema can do efficiently or safely.

**A2. RENAME TEST — the document id survives; the chunks, embeddings, and summaries do not.**
For a Notion page, renaming the page updates `last_edited_time` in Notion. Trace `document_indexing_sync_task.py`:
```python
last_edited_time = loader.get_notion_last_edited_time()
if last_edited_time == page_edited_time:
    logger.info(... "content unchanged, skipping sync" ...)
    return
```
`get_notion_last_edited_time` (`api/core/rag/extractor/notion_extractor.py:367-391`) does a bare page-retrieve and returns `data["last_edited_time"]`. **It is a timestamp comparison, not a content comparison.** Any edit that bumps the timestamp — including a pure title change or a whitespace fix — is indistinguishable from a full rewrite. On a "change" the task then does:
```python
index_processor.clean(dataset, index_node_ids, with_keywords=True, delete_child_chunks=True, session=session)
...
segment_delete_stmt = delete(DocumentSegment).where(DocumentSegment.document_id == document_id)
session.execute(segment_delete_stmt)
...
indexing_runner.run([document], session)
```
That is: purge every vector from the vector DB, hard-delete every `DocumentSegment` row, and re-run the full extract -> clean -> split -> index pipeline. **100% re-chunk. 100% new segment uuids. 100% re-index into the vector store.**

The re-embedding is partly mitigated — see D1 on the `Embedding` cache — but **the LLM summaries are not mitigated at all**, see C/D1.

For `website_crawl` it is worse: `sync_website_document_indexing_task.py` has **no change check whatsoever**. It goes straight to "clean old data", deletes all segments, and re-indexes on every sync click.

For `upload_file` there is no sync path at all — a renamed source file is a new upload and therefore a new Document with a new uuid and zero reuse.

**A3. MOVE TEST — for Notion, a move is a no-op on the id (page id is stable) but any resulting `last_edited_time` bump triggers the same full teardown as A2. For uploads, not applicable.**

**A4. FOLDER-RENAME TEST — there is no folder entity.** `Document` has no parent/folder FK; hierarchy exists only as whatever the Notion importer flattened into `data_source_info`. Since sync is per-document and manually triggered, a renamed Notion parent page does not cascade — but the flip side is that nothing propagates and there is no subtree operation at all. The concept our thesis is built on does not exist in Dify's schema.

**A5. DELETE→RESTORE — soft *archive* exists; delete is hard.**
`Document` has a genuine archive tier: `archived`, `archived_reason`, `archived_by`, `archived_at`, plus `enabled`/`disabled_at`/`disabled_by` (`dataset.py:597-603`). Archived documents are excluded from sync (per issue #38168's description: "skip archived ones"). This is better than Khoj or Cognita.
But actual deletion is a hard delete: `DatasetService.delete_document` ends in `session.delete(document); session.commit()` (`api/services/dataset_service.py:1995-1996`). No tombstone row, no `deleted_at`. A document deleted and re-added from the same Notion page gets a **new uuid** — there is nothing to resurrect.
Deletion *at the source* is not detected at all: `document_indexing_sync_task` on a deleted Notion page errors out and sets `indexing_status = ERROR`; it never tombstones or disables the document, which keeps serving stale chunks.

**A6. DUPLICATE TEST — this is Dify's strongest answer and our biggest threat. See D1.** Embedding work *is* deduplicated by content hash, globally, across documents, datasets, and source types. Parsing, chunking, and summarization are not.

### B. SYNC
- **B1. Per connector:**
  - **Notion:** timestamp-based change detection, then full re-crawl of that page. Not a delta — there is no "what changed inside the page" notion.
  - **Website crawl:** unconditional full re-crawl and full rebuild, no change detection.
  - **Upload file:** no sync.
  - **Online drive (`DatasourceProviderType.ONLINE_DRIVE`, `api/core/datasource/entities/datasource_entities.py:33`):** exists as a plugin type, but **has no sync path**. `document_indexing_sync_task` hard-returns for anything where `data_source_type != "notion_import"`. The `online_drive` type appears only in the interactive RAG-pipeline browse flow (`api/services/rag_pipeline/rag_pipeline.py:766-792`).
  - **Dropbox / SharePoint / OneDrive / Google Drive: no first-party connector.** `grep -rni "dropbox\|sharepoint\|onedrive\|google_drive"` over `api/` returns only a Dropbox string in a *tool* unit test (`api/tests/unit_tests/models/test_tool_models.py:580`). They would have to arrive as third-party `online_drive` plugins — and the plugin interface makes incremental sync impossible, see D3.
- **B2. No sync cursor or delta token is persisted for any connector.** The only sync state is `data_source_info["last_edited_time"]`, a single timestamp inside an unindexed JSON blob on the document row, and it exists for Notion only. There is no cursor table, no watermark column, no delta token. `OnlineDriveFileBucket.next_page_parameters` (`datasource_entities.py:361`) is within-request pagination only and is never persisted.
- **B3.** No webhooks, no push. Nothing subscribes to a provider change feed.
- **B4. No reconciliation pass exists.** There is no job that lists the source and diffs it against the document set. The nearest neighbours are `clean_unused_datasets_task` (garbage collection by inactivity) and the proposed "Sync All" button, which is just a loop over per-document sync clicks.
- **B5.** Deletion at source is undetectable (see A5).

### C. HISTORY
- **Location history: none.** `Document.name` is a mutable `String(255)`; there is no previous-name or previous-path record.
- **Version history: none.** No document version table, no content revisions. `Document` has a rich per-stage timestamp set (`processing_started_at`, `parsing_completed_at`, `cleaning_completed_at`, `splitting_completed_at`, `completed_at`) — but that is **job telemetry for the current run**, overwritten each sync, not lineage.
- **Tombstones: no.** Archive/disable flags for the current row (A5), hard delete for removal.

### D. ARCHITECTURE

**D1. Split answer, and the honest concession is significant.**

*Embeddings ARE content-hash keyed, globally.* `CacheEmbedding` (`api/core/rag/embedding/cached_embedding.py:24`) wraps the embedding model for all vector indexing (`api/core/rag/datasource/vdb/vector_factory.py:73`, `:295`). In `embed_documents`:
```python
hash = helper.generate_text_hash(text)
embedding = db.session.scalar(select(Embedding).where(
    Embedding.model_name == self._model_instance.model_name,
    Embedding.hash == hash,
    Embedding.provider_name == self._model_instance.provider).limit(1))
```
backed by `class Embedding` with `UniqueConstraint("model_name", "hash", "provider_name", name="embedding_hash_idx")` (`api/models/dataset.py:1331-1350`), where `generate_text_hash` is `sha256(str(text) + "None")` (`api/libs/helper.py:407-409`). This table is **not scoped to a tenant, dataset, or document** — the same chunk text embedded anywhere in the instance is a cache hit, and it is correctly keyed on the model so switching embedding models invalidates properly. **This is a direct, working implementation of "cache derived work by content hash so identical bytes reuse processing." It is better-factored than what our thesis describes, because it operates at chunk granularity rather than document granularity.**

Three real limits on it, all citable:
1. **It is TTL'd by creation date, not by last use.** `api/schedule/clean_embedding_cache_task.py` deletes every `Embedding` row where `created_at < now - PLAN_SANDBOX_CLEAN_DAY_SETTING` days (default **30**, `api/configs/feature/__init__.py:1253-1256`), running at 02:00 on a periodic day-of-month cron (`ext_celery.py:193-196`), gated on `ENABLE_CLEAN_EMBEDDING_CACHE_TASK`. A hot chunk that has been cached for 31 days is evicted regardless of how often it was hit. **So renaming a Notion page you imported more than a month ago costs a full re-embed anyway.**
2. It caches only the embedding *vector*. Extraction, cleaning, and splitting are re-run in full every sync (`indexing_runner.run`), as are the vector-store upserts and token accounting.
3. Embeddings are stored `pickle.dumps`'d in a `BinaryData` column — an unbounded-growth Postgres table, which is presumably why the blunt TTL exists.

*Everything else IS tied to the row and destroyed with it.* `DocumentSegment.index_node_hash` (`dataset.py:939`) stores the chunk content hash but is **never used for incremental diffing** — the sync task deletes segments wholesale rather than comparing hashes. And most importantly, **LLM summaries are keyed to the chunk uuid, not to content**: `DocumentSegmentSummary.chunk_id` is commented "corresponds to DocumentSegment.id or parent chunk id" (`dataset.py:1849-1850`), and joins are `DocumentSegment.id == DocumentSegmentSummary.chunk_id` (`api/tasks/regenerate_summary_index_task.py:91-92`). Since the sync task hard-deletes all `DocumentSegment` rows and `indexing_runner` mints fresh uuids, **every summary is orphaned and must be regenerated by an LLM on every sync.** That is the single most expensive derived artifact in the system and it has zero content-hash protection. This is our clearest wedge against Dify.

**D2. Enrichment/processing is pluggable.** `IndexProcessorFactory` (`api/core/rag/index_processor/index_processor_factory.py`) dispatches on `doc_form` / `IndexStructureType`; extractors live under `api/core/rag/extractor/`; the whole "RAG pipeline" subsystem (`api/services/rag_pipeline/`) lets users compose ingestion as a workflow graph. Summary generation is a separate opt-in stage (`Document.need_summary`, `dataset.py:612`) with its own tasks.

**D3. New connector cost is low, and that is exactly the problem — the interface cannot express a delta.** A datasource is a plugin (out-of-process, so **no DB access**, which is architecturally clean). For an online drive the entire contract is two methods (`api/core/datasource/online_drive/online_drive_plugin.py`): `online_drive_browse_files` and `online_drive_download_file`. And the file entity is:
```python
class OnlineDriveFile(BaseModel):
    id: str; name: str; size: int; type: str  # "folder" or "file"
```
(`datasource_entities.py:342-350`). **No mtime, no version, no etag, no content hash, no delta cursor.** A plugin author literally has no field in which to return "modified since" or "changed since token X". So even if someone writes a SharePoint or Dropbox plugin, Dify's architecture forces it into browse-and-download-everything. This is a structural, not incidental, gap — and it is the strongest architectural argument that we are not redundant.

**D4. Vector store is very swappable.** `api/core/rag/datasource/vdb/vector_type.py` enumerates ~32 backends behind `vector_base.py` + `vector_backend_registry.py` + `vector_factory.py`. Best coverage of the three products by far.

### E. PRACTICALITIES
**License is a modified Apache-2.0 with commercial restrictions**, not plain Apache-2.0 (GitHub reports `NOASSERTION`). Two added conditions in `LICENSE`: you may not "use the Dify source code to operate a multi-tenant environment" without written authorization, and you may not remove or modify the LOGO/copyright in the `web/` frontend. For anyone building a hosted multi-tenant knowledge product, **that is a disqualifying restriction** — and a genuine competitive opening.
Maintenance: extremely healthy. 153,139 stars, 24,177 forks, 947 open issues, release `1.16.1` (2026-07-28), commits the same day as this research (2026-08-21). Provider coverage for *ingestion*: upload, Notion, website crawl, plus plugin types `local_file` / `online_document` / `website_crawl` / `online_drive`. Production scale: unambiguous — Dify Cloud is a large commercial multi-tenant service, with billing, vector-space quotas (`FeatureService.get_features(...).vector_space.limit`), and tenant plan tiers throughout the code.

### F. ISSUES
The best evidence is **issue #38168 / PR #38169, "feat: add batch sync for Notion and Website documents in knowledge base"** (open, https://github.com/langgenius/dify/issues/38168). Its own problem statement is a description of Dify's sync model:

> "there is no way to sync multiple documents at once, nor a way to trigger a full sync for all documents in the knowledge base without clicking each one individually. This makes it tedious to keep a large Notion-backed knowledge base up to date after content changes."

and, on scope: "file-upload documents have no sync concept and are excluded." The proposed remedy is a UI button that loops per-document sync calls and polls every 2.5s for up to 5 minutes — i.e. Dify's answer to "keep a knowledge base in sync with its source" is still N independent full-rebuild jobs, with no cursor and no diff.

Also: #29932 "Notion pages cannot be synced" (closed, https://github.com/langgenius/dify/issues/29932); #20018 "knowledge-base backup & recover/reload" (closed, https://github.com/langgenius/dify/issues/20018), which asks for capability our version/tombstone model would provide; #39999 "fix: restore vectors when segments are re-enabled via API" (open, https://github.com/langgenius/dify/pull/39999), evidence that the disable/enable lifecycle already leaks vector state; #40700 "fix(dataset): debounce edited segment summary regeneration" (open, https://github.com/langgenius/dify/pull/40700), direct evidence that redundant summary regeneration is a live, acknowledged cost — exactly the artifact with no content-hash cache.
Searches for rename/move/orphan complaints returned nothing on point. Honest read: Dify's users mostly upload files rather than sync live sources, so they never hit the rename problem, because Dify never offered the live-sync workflow that would expose it.

### Where Dify is better than us / where we may be redundant
This is the section to take seriously.
1. **The `Embedding` cache is our "cache derived work by content hash" thesis, already shipped, at chunk granularity, model-aware, global across datasets and providers.** If we pitch content-hash caching of embeddings as a differentiator, a Dify user will correctly say they already have it. Our differentiation has to be: (a) it also covers parsing, chunking, and *summaries*, and (b) it is not evicted by a 30-day creation-date TTL.
2. Dify already uses provider-native ids (Notion page id) rather than titles, so "identity independent of filename" is not novel to them for their one real connector.
3. 32 vector backends and a mature plugin system are engineering we would have to match.
4. The `archived` / `enabled` two-tier soft state on `Document` is more nuanced than a naive tombstone.

### Where we are clearly not redundant
1. **Change detection is a timestamp compare, so a rename triggers a full teardown-and-rebuild** — segments deleted, uuids regenerated, vector index purged, summaries destroyed. Even with the embedding cache hitting, the chunk pipeline and every LLM summary are recomputed.
2. **Summaries — the expensive derived artifact — are keyed to a uuid that is destroyed on every sync.** No content-hash protection whatsoever.
3. **No cursor, no delta, no reconciliation, no webhooks, no scheduled sync.** Sync is a human clicking a button, per document.
4. **The `OnlineDriveFile` interface has no field for mtime, version, etag, or delta token**, so Dropbox/SharePoint/Drive plugins cannot do incremental sync even in principle.
5. **No folder entity, no location history, no version history, no tombstones.**
6. **The commercial multi-tenant restriction in the license** is a market opening independent of any technical argument.

**Verdict:** Dify has the durable-uuid half of our thesis and a genuinely good global content-hash embedding cache, but its change detection is a bare `last_edited_time` compare that reacts to a rename by purging all segments and vectors and regenerating every LLM summary; there is no cursor, no delta, no scheduled sync, no reconciliation, no folder or history model, and its cloud-drive plugin interface has no field in which a connector could even report what changed.
**Threat to us:** moderate — the chunk-level `Embedding` hash cache directly overlaps our caching claim and is shipped at enormous scale, so we cannot sell content-hash caching as novel; but Dify has no incremental-sync machinery, no history, path/uuid-fragile summaries, and a license that bars multi-tenant use, so the identity-and-sync core of our thesis stands.

---

---

# G. Synthesis

## G1. Comparison table

Thirteen products. Six fail the screen outright. Rename cost is stated for the
best-case connector each product actually ships.

| Product | Syncs external sources? | Durable identity? | Rename cost | History? | Verdict |
|---|---|---|---|---|---|
| **RAGFlow** | **Yes — 27 Go connectors incl. Dropbox, SharePoint, GDrive, GCS, WebDAV; windowed delta, persisted `poll_range_*`, opt-in PRUNE** | **Yes** — `Hash128(kb_id:connector_id:source_id)` from the provider's object id; connectors forbidden to mint ids | **Dropbox/SharePoint: zero** (content fingerprint). **Google Drive: full re-parse + re-embed** — `fingerprint()` hashes `name` + `modified_time` alongside `md5` | No location history, no versions on the sync path, **no tombstone column**; git-like `file_commit` exists but the syncer never calls it | The only real competitor. Solved identity, did not solve reuse or history |
| **Dify** | Partly — Notion (timestamp compare) and website (unconditional rebuild), **user-clicked, never scheduled**; no cloud-drive sync | **Yes for Notion** — `Document.id` uuid + Notion page id in an unindexed JSON blob | Full teardown: all `DocumentSegment` rows hard-deleted, new uuids, vector purge, **every LLM summary regenerated**. Embeddings survive via the hash cache — unless >30 days old | Archive/disable flags; hard delete; no versions, no location history, no folders | Best content-hash embedding cache in the sweep; no sync engine, no history |
| **Open WebUI** | Barely — browser-side directory manifest diff; **no server connector, no cursor, no scheduler**; OneDrive/SharePoint is a file *picker* | **No** — per-upload uuid, matched on `(path, filename)` | Delete + re-upload + re-parse + re-embed. **Folder rename re-embeds the whole subtree** | None; `sync/cleanup` hard-deletes row, vectors, per-file collection and blob | The reference implementation of the problem, at 149k stars |
| **AnythingLLM** | Per-document polling of `link/youtube/confluence/github/gitlab/gitea/drupalwiki`; **no storage providers, no discovery of new or deleted files** | **No** — uuid4 per row; the embedding cache is keyed `uuidv5(fullpath)` | Cache miss → full re-embed | None; hard delete plus a `cleanup-orphan-documents` job | Right mechanism (persistent vector cache), wrong key |
| **Khoj** | Yes — GitHub + Notion re-crawled every 22–25h; desktop client watches local folders. **No storage providers** | **No** — `md5(path + chunk_text)`; the path is *inside the embedded vector* | **100% of a file's chunks re-embedded.** Folder rename re-embeds the subtree | None; hard deletes throughout | AGPL, pgvector-only. Has the best idea we lack: chunk-level hashing |
| **Cognita** | `INCREMENTAL` mode exists, local dir / TFY blob / web only — **archived** | **No** — `data_point_fqn` *is* the path; no document table at all | Full re-embed **plus an orphaned duplicate** still answering queries | None | Archived. Change detection built on `str(os.lstat(path))` |
| **Quivr** | **Deleted.** v0.0.322 had Dropbox + Azure/SharePoint + GDrive + Notion + GitHub; `main` today is a RAG library | **No** — `DBSyncFile.path`; `# NOTE: we are filtering based on file path names in sync !` | Full re-download + re-embed; renames often invisible (`last_modified` watermark) | None; no tombstone — caused bug #3302 | Abandoned 13 months. The strongest validation of the thesis |
| **R2R** | **No** — upload/raw_text/chunks only | **No, actively worse** — `generate_document_id(filename, user_id)` | New document row | None; no content-hash column at all | Screened out; stalled since 2025-11 |
| **Morphik** | **No** — connectors are an OAuth file picker (`list_files` + `download_file_by_id`) | **No** — `uuid4()` per ingest; provider id kept as inert metadata | Invisible; re-clicking the same file creates a second document | None | Screened out; connectors sit under a non-OSI `ee/` tree |
| **Trieve** | **No** for storage; recurring **web** crawl only | **Delegated** — client-supplied `tracking_id`; upsert preserves row id *and* Qdrant point id | Caller's problem; embeddings recomputed on every upsert regardless | None | Screened out; dormant since 2026-01 |
| **Haystack** | **No** — SharePoint/GDrive integrations are stateless fetchers | Content-derived id — but `meta` (and therefore `file_path`) is inside the sha256 | New id, orphaned old chunks | None | Screened out as a competitor; **best Layer 3/4 candidate** |
| **txtai** | **No** — `cloud/` syncs the *index archive*, not sources | Delegated — caller-supplied ids, `upsert` updates in place | Caller's problem | None | Screened out; solid Layer 3/4 fallback |
| **Verba** | **No** — one-shot readers | n/a | n/a | None | **Repository archived**, project discontinued |

## G2. Does any of them solve durable identity?

**No — but the honest answer is narrower and less comfortable than "none of them."**

**RAGFlow solves the identity half, and we must stop claiming it as a differentiator.**
`Hash128(kb_id : connector_id : source_id)` is durable, path-free and filename-free, it is
derived from the provider's stable object id, and the connector README enforces it as an
invariant ("Do not write to the RAGFlow DB, create final document IDs, persist
checkpoints, or trigger parsing inside a connector") — the same boundary our
`tests/test_layering.py` enforces. On Dropbox and SharePoint, a rename or move costs them
literally nothing. Our A1/A2/A3 demo does not embarrass RAGFlow.

**Nobody solves the rest of it.** Of thirteen products:

- **Zero** have a tombstone. Every one hard-deletes. RAGFlow's `document` table has no
  `deleted_at`; Open WebUI's `sync/cleanup` removes row, vectors and blob; Quivr's
  omission produced a filed bug (#3302) where a user-removed file silently came back.
- **Zero** have location history. Not one product can answer "where did this document
  live before, and what was it called". RAGFlow has the machinery — `file_commit_item`
  records `rename`, `old_location/new_location`, `old_name/new_name` — and the syncer
  never touches it.
- **Zero** have version history on a synced document.
- **Zero** have folder identity as a first-class entity with subtree operations. Open WebUI
  reconstructs folder paths by string-joining `parent_id` chains, which is why a folder
  rename re-embeds everything under it. AnythingLLM's users are still asking for folders
  (#3888).
- **Zero** reuse derived work across sources. RAGFlow namespaces ids by
  `kb_id + connector_id`, so the same file in two knowledge bases is embedded twice —
  and their own issue **#18116** is users hitting the collision from the *legacy* scheme
  that tried to be global.
- **One** has genuine content-hash reuse of derived work: **Dify's** `Embedding` table,
  `UNIQUE(model_name, hash, provider_name)`, global across tenants and datasets and
  correctly model-scoped. It is real, it is at chunk granularity, and it is better
  factored than a document-level cache. It is also evicted after ~30 days *by creation
  date*, and it covers only the embedding vector — not parsing, not chunking, and
  crucially not summaries.

**The thesis survives, restated more precisely.** "Durable document identity" is table
stakes against RAGFlow. What no one has built is the layer *underneath* identity:
content-addressed derived work that is reused across paths, connectors, knowledge bases
and providers, plus tombstones, location history and version history so that delete,
restore, move and folder-rebase are cheap and auditable rather than destructive.

Two corrections we should make to our own design as a result:

1. **Hash at chunk granularity, not document granularity.** Khoj re-embeds only the
   chunks whose content changed (`hashes_for_file - existing_entry_hashes`); Dify's cache
   is per-chunk. If we invalidate a whole document's derived work on a one-byte edit, we
   are *worse* than both on the most common event while being better on the rarer one.
2. **Be ready to defend keeping the path out of the embedded text.** Khoj, Dify and
   Cognita all deliberately prepend the filename to the text they embed, for retrieval
   quality — Khoj does it in three separate processors with the comment "Append base
   filename to compiled entry for context to model". Path-independent identity requires
   the path to live in a metadata field. We need evidence that this does not cost recall.

## G3. Best candidate as our Layer 3/4 (processing + retrieval), not a competitor

**Haystack (deepset-ai/haystack).** Apache-2.0, 26.3k stars, 415 contributors, v3.0.0
released 2026-07-20, commits today. Roughly 20 swappable document stores. Its component
and pipeline model maps almost one-to-one onto our processor DAG, and its
`DuplicatePolicy` gives us the reuse gate for free.

The decisive detail: `Document.id` is assignable —
`self.id = self.id or self._create_id()` in `haystack/dataclasses/document.py`. Pass our
own id and Haystack never runs its own derivation, so our identity engine stays
authoritative and `DuplicatePolicy.SKIP` becomes exactly the content-hash reuse check we
want. It also explains why Haystack is not a competitor: it has no sync state, no cursor,
and no storage connectors beyond stateless fetchers. It is a library that runs when we
call it — which is precisely what a Layer 3/4 should be.

Runner-up: **txtai** (Apache-2.0, v9.12.0, remarkably stable API, caller-owned ids,
`checkpoint=` for resumable indexing). Lighter to embed, but it owns its own index format,
so "swappable vector store" is shallower than Haystack's.

Do **not** adopt: Trieve (dormant seven months, despite the best upsert semantics of the
three), Verba (archived), Cognita (archived), Quivr core (abandoned 13 months).

One design idea worth stealing regardless of choice: Cognita's `BaseDataLoader` contract —
one async generator, `load_filtered_data(data_source, dest_dir, previous_snapshot, ...)`,
framework-supplied snapshot, **no DB access for the loader**. Small, clean, and the same
shape as our six-method connector contract. Its one flaw is instructive: it makes the
loader responsible for inventing its own `data_point_hash`, and two of three loaders
invented broken ones (`str(os.lstat(path))`, and a directory-level `updated_at`). Our
connector contract should *never* let a connector define the change signal.

## G4. Who we should genuinely worry about

**1. RAGFlow — high, and it is not close.** Apache-2.0 with no rider, 89k stars, v0.27.0
released two days ago, a dedicated Go syncer binary with NATS/JetStream, per-`(connector, kb)`
locking, windowed delta, resumable checkpoints, `ErrPruneUnsupported`, a 600-line connector
developer guide, 27 Go connectors plus 36 Python ones, and community connector PRs landing
weekly. They have provider coverage we will not out-build and they already got identity
right. Our surviving wedge is narrow and must be stated as such:

- **Content-hash-keyed derived-work reuse** across knowledge bases, connectors and
  providers. Theirs is keyed to `(kb_id, connector_id, source_id)` — their own #18116 and
  #14628 show users pushing on this.
- **Location history, version history and tombstones on the sync path.** They built the
  git-like `file_commit` model and never wired it to the syncer. Delete is destructive and
  PRUNE is off by default, so today RAGFlow either serves deleted documents forever or
  loses them irrecoverably.
- **Google Drive re-embeds on a pure rename** (`google_drive.go:1095` hashes `name` and
  `modified_time` next to `md5`). Citable, and non-trivial for them to fix — dropping
  `name` would also break the rename propagation that PR #18590 was added to provide.
- **Metadata-first sync.** Dropbox and SharePoint download every file on every cycle to
  compute the hash. At enterprise scale that is real bandwidth and API quota.

**2. Dify — moderate, for one specific reason.** 153k stars, a large commercial cloud, 32
vector backends, and the `Embedding` table already does global chunk-level content-hash
caching. We cannot sell "cache derived work by content hash" as novel. What we can sell is
that ours also covers parsing, chunking and **summaries** — Dify keys
`DocumentSegmentSummary.chunk_id` to a segment uuid that its sync task hard-deletes, so
every sync regenerates every LLM summary with an LLM call (PR #40700 is them debouncing
exactly this cost). Their mitigation: the modified-Apache license forbids operating a
multi-tenant environment, which is a market opening independent of any technical argument.

**3. Open WebUI — low as a competitor, high as a dependency risk.** It will not solve this
without redesigning its file model, and it currently treats identical content as a user
error (`DUPLICATE_CONTENT`). But 149k stars is where the pain actually lives, and its
`external/connections` retrieval-proxy API is a ready-made surface for us to sit behind.
If someone else plugs into it first, that channel closes.

**Not worried about:** R2R (stalled 14 months, filename-derived ids), Morphik (uuid4 per
ingest, non-OSI `ee/`), Trieve, Verba (archived), Cognita (archived), Quivr (abandoned),
Khoj (AGPL, personal-notes market), AnythingLLM (no storage providers), and the two
libraries, which are components rather than rivals.

**The single most useful finding in this sweep** is not a competitor at all. It is that
Quivr — 39k stars, funded, with Dropbox *and* SharePoint shipped — keyed sync on
`path`/`name`, watermarked on `last_modified`, never called Microsoft Graph `/delta` or
persisted a Dropbox cursor, computed `file_sha1()` and never used it, collected exactly
the bug reports our test matrix predicts, and then deleted the entire module and retreated
to being a RAG library. The problem defeated them architecturally, in the specific ways
our layering rule and content-hash cache exist to prevent.
