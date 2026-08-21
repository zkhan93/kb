# Ingestion infrastructure as a substitute: unstructured-ingest, Airbyte, Nango, Meltano, Fivetran

Adversarial review. Question asked: *is our durable-file-identity platform redundant
because one of these already does it?* Everything below is read from source at a
pinned commit, not from marketing.

Sources read:
- `unstructured-ingest` @ `9c0dc2b` (2026-08-20), version `1.10.4`, Apache-2.0 (`LICENSE.md`)
- `unstructured` (the partitioner) @ main, Apache-2.0
- `airbyte` @ main (sparse), `nango` @ main
- Vendor docs for Fivetran / Meltano / Airbyte where source is not the authority

**Bottom line up front:** none of them solve durable document identity. The most
interesting result is not "they don't do it" — it is *where* they fail. In
unstructured-ingest the failure is structural and reaches all the way down into
`unstructured`'s element IDs, which are salted with the **filename**. A rename
changes the ID of every element in the document. That is the opposite of our P4.

---

## 1. Unstructured.io / unstructured-ingest

The closest thing to our system that exists: source connectors → download →
partition → chunk → embed → destination (vector DB) uploaders, with a caching
layer that skips work between runs. So the comparison has to be precise.

### 1.1 The shape of the thing

`unstructured_ingest/pipeline/pipeline.py` runs a fixed, hardcoded sequence of
steps (`indexer → filter → download → uncompress → partition → chunk → embed →
stage → upload`). Each step is a `PipelineStep`
(`unstructured_ingest/pipeline/interfaces.py`) with a `cache_dir` under
`context.work_dir`, which defaults to
`~/.cache/unstructured/ingest/pipeline` (`unstructured_ingest/interfaces/processor.py:8`).

It is a **library / CLI**, not a service. There is no daemon, no scheduler, no
database, no event bus. State is *files on local disk in a working directory*.
`Pipeline.run()` is one batch pass over a source. This matters for every answer
below: "incremental" here means "a local directory of cached step outputs
happened to survive between two invocations."

The pipeline is also **not a DAG of declared dependencies** — the step order is
literal Python in `pipeline.py`. Adding a new enrichment (summary, entities,
page index) is not a plugin; it is a fork.

### 1.2 A — IDENTITY

**A1. What identifies a document.** `FileData.identifier: str`
(`unstructured_ingest/data_types/file_data.py:37-45`), plus
`SourceIdentifiers{filename, fullpath, rel_path}`. There is no content hash
field in the model. `metadata.version` is a free-form string that each
connector fills however it likes.

Whether `identifier` is stable across rename/move is **per connector**, and the
split is stark:

| Connector | `identifier` | Stable across rename/move? |
|---|---|---|
| all fsspec (S3, GCS, Azure, **Box**, **Dropbox**, **SFTP**) | `uuid5(NAMESPACE_DNS, file_path)` — `processes/connectors/fsspec/fsspec.py:248` | **No.** It is a hash of the path. |
| local folder | `str(file_path.resolve())` — `connectors/local.py:133` | **No.** It *is* the path. |
| GitHub | `uuid5(NAMESPACE_DNS, full_path)` — `connectors/github.py:430` | **No.** |
| Databricks volumes | `uuid5(NAMESPACE_DNS, file_info.path)` — `connectors/databricks/volumes.py:146` | **No.** |
| OneDrive / **SharePoint** | `drive_item.id` — `connectors/onedrive.py:324` | **Yes** (Graph item ID). |
| Google Drive | `file_id` — `connectors/google_drive.py:443` | **Yes.** |
| Confluence / Jira / Salesforce / Zendesk / Notion | native record ID | Yes (not filesystems). |

So for the two providers we care most about, the answer is opposite: SharePoint
gets a stable ID by accident of Graph, **Dropbox does not** — even though the
Dropbox connector is *sitting on* a stable `id` and a server-computed
`content_hash`. It uses neither for identity: `connectors/fsspec/dropbox.py:177`
takes Dropbox's `content_hash` and files it under
`metadata.version` — a display/version string — while identity remains
`uuid5(path)` inherited from `FsspecIndexer`. The information needed for durable
identity is *fetched and then thrown away*.

**A2. THE RENAME TEST.** Two behaviours, neither correct.

*Path-identified connectors (Dropbox, S3, SFTP, local):* rename ⇒ new
`uuid5(path)` ⇒ new `identifier` ⇒ a different index JSON filename
(`pipeline/steps/index.py:42`, `record_hash = get_hash(extras=[file_data.identifier])`)
⇒ a different partition cache filename (`steps/partition.py:40`, keyed on the
*index file's name*) ⇒ a different chunk file ⇒ a different embedding file.
**Everything is recomputed from scratch: download, partition, chunk, embed.**
And because destination uploaders stamp `record_id = file_data.identifier`
(e.g. `connectors/astradb.py:369`, `azure_ai_search.py:119`,
`delta_table.py:102`) and delete only rows matching *that* record_id before
upsert (`astradb.py:531-537 delete_by_record_id`), the old vectors are **not**
deleted. A rename permanently orphans the previous copy in the vector store and
inserts a duplicate. This is the exact failure our VISION.md §1 attributes to
"one-shot dump files into a vector DB" tools, present in the most
document-native tool in the category.

*ID-identified connectors (SharePoint, OneDrive, GDrive):* `identifier` survives,
so the partition/chunk/embed cache filenames survive, and
`should_partition()` (`steps/partition.py:34-37`) returns
`not filepath.exists()` = False ⇒ **partition is skipped**. This is a real
partial win and the strongest thing in the category. But it is undermined twice:

1. `Downloader.get_download_path()` is `download_dir / rel_path`
   (`interfaces/downloader.py:37-46`) — **path-derived**. A rename means the
   file is re-downloaded under the new path, and the old download lingers as an
   orphan. Bytes are re-fetched for a pure metadata change.
2. It only holds if `work_dir` persisted since the last run. `--delete-cache`
   (`pipeline/pipeline.py:125`) and per-step `iter_delete`
   (`pipeline/interfaces.py:184-188`) exist to wipe it, and every containerised
   invocation loses it by default. The "skip" is a warm local disk cache, not a
   durable registry.

And even in the good case the retention is **accidental, not semantic**: nothing
in the system records "this document was renamed". There is no event, no
location history, no rename concept anywhere in the codebase.

**A2b. The deepest cut — `unstructured` element IDs are salted with the filename.**
In the partitioner (`unstructured/documents/elements.py:789-802`):

```python
def id_to_hash(self, sequence_number: int) -> str:
    data = f"{self.metadata.filename}{self.text}{self.metadata.page_number}{sequence_number}"
    self._element_id = hashlib.sha256(data.encode()).hexdigest()[:32]
```

Identical bytes at a different filename produce **completely different element
IDs for every element**. Derived work is content-addressed *plus filename* — so
it is not content-addressed. Renaming a file changes the identity of everything
derived from it, all the way down. (The default is worse still: with
`unique_element_ids=True` the ID is `str(uuid.uuid4())` — `elements.py:805-808`
— i.e. non-deterministic across runs.)

**A3. THE MOVE TEST.** Same as rename, and identical mechanics: the fsspec
identifier is `uuid5(full path)`, so moving between folders changes it. For
SharePoint/OneDrive the `drive_item.id` survives a move, so the partition cache
survives, but `rel_path` changes ⇒ re-download, and `record_locator`'s
`server_relative_path` silently becomes the new path with no history of the old
(`connectors/onedrive.py:335-337`).

**A4. THE FOLDER-RENAME TEST.** Catastrophic for path-identified connectors:
every `uuid5(path)` under the renamed folder changes at once, so an *N*-file
folder rename triggers *N* full re-partitions, *N* re-embeddings, and *N*
orphaned record_id groups in the destination. There is no folder entity in the
data model at all — `grep` finds no folder/directory identity concept; folders
exist only as string prefixes inside `fullpath`. For SharePoint the item IDs
survive, so a folder rename is comparatively cheap — but again only by luck of
the provider, and downloads still all re-run.

**A5. THE DELETE→RESTORE TEST.** There are no deletes. A repo-wide search for
deletion semantics finds **zero** occurrences of `tombstone`, `orphan`, or
soft-delete in `unstructured_ingest/`. The only `delete*` hits are (a)
`delete_cache` for the local work dir, (b) `delete_by_record_id` in destination
uploaders, which deletes only the record currently being re-uploaded. A file
deleted at the source is simply *absent from the next listing*, and absence is
not an event — the indexer is a generator that yields what it sees. Its vectors
stay in the destination forever. Restore = re-appears in the listing = treated
as brand new (path-based) or as a cache hit (ID-based); either way there is no
"restored" concept and no history to keep intact.

**A6. THE DUPLICATE TEST.** No reuse. Two identical files at two paths get two
`uuid5(path)` identifiers, two download paths, two partition cache files, two
embed runs, two record_id groups. Cross-source dedup is impossible by
construction: the cache keys mix in `connection_config`
(`steps/download.py:171-185`, `steps/index.py:72-84`), so the same bytes reached
via two different connectors — or even the same connector with a different
credential — can never share a cache entry. `BatchFileData.populate_identifier`
(`data_types/file_data.py:90-99`) does hash a set of identifiers into a uuid5,
but that is batching for record-style sources, not content dedup.

### 1.3 B — SYNC / INCREMENTAL

**B1. Modes.** There is exactly one mode: **full listing, every run.** No
`full_refresh` / `incremental` / `dedup` distinction exists. The "incremental"
story is entirely the `should_*` short-circuits.

**B2. What state persists, and how skipping is decided.** Local files under
`work_dir`, one directory per step, filenames as deterministic hashes. There is
no manifest, no cursor, no DB — the *presence of a file with the expected
hashed name* is the state.

- `DownloadStep.should_download()` (`steps/download.py:48-64`): re-download if
  `re_download`, or the download path doesn't exist, or
  `download_path.stat().st_mtime < remote_modified`. **Timestamp comparison, not
  hash comparison.** Consequences: a source that touches mtime without changing
  bytes forces a full re-partition (it sets `file_data.reprocess = True`, which
  invalidates partition/chunk/embed); a source that changes bytes without
  advancing mtime is missed entirely; clock skew is a correctness bug. Dropbox's
  `content_hash` is available in `file_info` and is *not* used for this decision.
- `PartitionStep.should_partition()` (`steps/partition.py:34-37`): partition
  unless `context.reprocess or file_data.reprocess` — otherwise skip iff the
  output file already exists. Same for `should_chunk`
  (`steps/chunk.py:34-37`) and `should_embed` (`steps/embed.py:34-37`).

So the cache key chain is:
`index = H(index_cfg, conn_cfg, identifier)` →
`partition = H(partition_cfg, index_filename)` →
`chunk = H(chunk_cfg, partition_filename)` →
`embed = H(embed_cfg, chunk_filename)`.

One good property worth stealing: because chunk keys on the *partition output
name* and not on chunk-relevant source state, changing the chunker config
re-chunks without re-partitioning. That is a genuine artifact-reuse gradient —
the same idea as our `content_hash + processor + version + config` key, but
anchored on `identifier` instead of on content. Swap the anchor and it becomes
our P4. That substitution is the whole difference between the two systems.

**B3. DELETIONS at source.** Not handled. Not detected. Not representable. See
A5. This is not a gap they are working around; there is no place in the data
model to put the answer.

**B4. Push/webhook.** None. No connector registers a webhook, subscribes to a
change feed, or long-polls. Searching source connectors for
`delta`/`deltaLink`/`cursor`/`checkpoint`/`since=` returns only SQL DB-API
cursors and Delta Lake table references — no change-feed usage anywhere.

### 1.4 C — HISTORY

- **C1. Location history:** none. `SourceIdentifiers` holds only the current
  path; each run overwrites the index JSON in place.
- **C2. Version history:** none. `metadata.version` is a single scalar (etag for
  OneDrive at `connectors/onedrive.py:333`, Dropbox `content_hash` at
  `fsspec/dropbox.py:177`) that is overwritten, and nothing compares it across
  runs — the skip logic uses mtime, not version. Destination writes are
  delete-then-insert on record_id, which actively destroys the prior version.
- **C3. Tombstones:** none; see A5. Hard delete of the *current* record on
  re-upload, and no delete at all for records whose source vanished.

### 1.5 D — ARCHITECTURE

**D1. Content-addressed and reusable?** No. Derived work is keyed on
`identifier + config + connection_config`, i.e. per-source-per-credential, and
in the partitioner itself on `filename`. It is per-pipeline-configuration, not
content-addressed. Nothing can be shared across two sources.

**D2. Connector interface — is it worth copying?** Partly, and this is the most
useful thing in the whole review. The decomposition
(`unstructured_ingest/interfaces/`) is: `ConnectionConfig` + `AccessConfig`
(secrets, redacted from logs) / `Indexer` (list → yield `FileData`) /
`Downloader` (fetch bytes → `DownloadResponse`) / `UploadStager` / `Uploader`,
each paired with a pydantic `*Config`, and registered as a
`SourceRegistryEntry` / `DestinationRegistryEntry` in
`processes/connectors/__init__.py`. `Indexer.run()` is a *generator* of
`FileData`, and `is_async()` lets each process opt into async
(`interfaces/indexer.py`).

Good ideas to take:
- separating **enumerate** from **fetch bytes** as distinct objects with distinct
  configs — we have this as `list_changes` vs `get_content`, and their split
  validates it;
- `AccessConfig` as a separate secrets-bearing model that is redacted
  everywhere;
- a `precheck()` method on the connector for fail-fast credential/permission
  validation before any work (`connectors/sharepoint.py:_precheck_site`) — we
  should add this to our six-method contract;
- generator-based listing so memory stays flat on large sources;
- `Filterer` as a pipeline-level process (glob + max size,
  `processes/filter.py`) rather than per-connector filtering logic.

Cost of a new connector: roughly 300–600 lines. `connectors/onedrive.py` is
~750 lines; `sharepoint.py` is ~1000. That is not "a weekend"; it is because
each connector re-implements retry, permission normalisation, and path
arithmetic. `docs/connector_development.md` (355 lines) is a decent tutorial but
is **stale**: it documents `unstructured_ingest.v2.*` import paths throughout,
and the `v2` package no longer exists (it was flattened). Interface stability is
poor — the whole thing was a `v2` rewrite of a `v1`.

**D3. Operational shape.** Apache-2.0 Python library + CLI. No server. The
managed **Unstructured Platform / Serverless API** is the commercial product and
is where scheduling, connector management, and the good partitioning models
live; the OSS `unstructured` partitioner's high-accuracy strategies
(`hi_res` on their models) are steered toward the hosted API. Comment in
`connectors/local.py`-adjacent docs (`docs/connector_development.md`: "This
data gets hidden in all logs (**and encrypted in our platform solution**)")
confirms the OSS/platform split is explicit in-repo.

### 1.6 E — PRACTICALITIES

**E1. License / health.** `unstructured-ingest` and `unstructured` are both
Apache-2.0 (`LICENSE.md`, 201 lines, unmodified). Genuinely open, no BSL, no
"enterprise edition" gate in the repo. Active: last commit on the day of this
review, version 1.10.4. The gating is not the license — it is that the
document-parsing quality that makes Unstructured valuable is partly behind their
API, and that the OSS library is a batch tool with no state store.

**E2. Dropbox and SharePoint coverage.**
- **Dropbox:** exists, via `dropboxdrivefs` through the generic fsspec layer
  (`connectors/fsspec/dropbox.py`, 220 lines). Full `ls` listing. **No Dropbox
  cursor, no `/files/list_folder/continue`, no longpoll, no webhook.** Identity
  is `uuid5(path)`. Its own `content_hash` is demoted to `metadata.version`.
- **SharePoint:** a real, invested connector (`connectors/sharepoint.py`, ~1000
  lines, with Graph `$batch` permission fetching, `Retry-After` handling,
  exponential backoff, Teams channel mode). Identity is the stable Graph item
  ID. **But it does not use Graph delta.** Listing is
  `folder.children.get().execute_query()` recursed from a root
  (`connectors/onedrive.py:266-277`) — a **full recursive enumeration on every
  run**. The single most valuable primitive for change detection on SharePoint
  (`/delta` with a `deltaLink`, which reports moves *and* deletes) is unused.
  This is why deletions are invisible: the connector never asks the API a
  question whose answer includes them.

**E3. Search evidence (counts from the pinned checkout).**
- `tombstone` in `unstructured_ingest/`: **0 hits.**
- `orphan` in `unstructured_ingest/`: **0 hits.**
- source-deletion handling: **0 hits.** All 15 `deleted` matches are log strings
  in *destination* uploaders reporting rows removed during a delete-then-insert
  of the record currently being processed (`astradb.py:540`, `milvus.py:350`,
  `pinecone.py:348`, `mongodb.py:368`, `sql/sql.py:493`, …).
- `rename` / `moved` as a concept: **0 hits.** No rename or move event, field,
  or branch exists.
- `delta`/`deltaLink`/`cursor` in source connectors: 0 relevant hits (only SQL
  DB-API cursors and Delta Lake).
- content-hash-based skip: 0. The only hashing in the skip path is hashing of
  *config + identifier* to make filenames.

### 1.7 Verdict on unstructured-ingest

**Durable document identity: NO.** Not partially — the design is anchored on the
wrong thing at three separate layers, and the deepest one (`element_id` salted
with `filename`) would have to change in the `unstructured` partitioner itself.
Where identity happens to be stable (SharePoint, GDrive), that stability is
inherited from the provider and is never *used* as identity — it is used as a
cache-key salt, with no history, no rename event, no tombstone, and a
path-derived download cache that re-fetches anyway.

What it is genuinely good at, and what we are not: a broad, working, Apache-2.0
set of document connectors, a solid partitioner, and destination stagers for a
dozen vector stores.
