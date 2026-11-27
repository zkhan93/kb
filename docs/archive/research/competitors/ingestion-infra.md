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
~840 lines; `sharepoint.py` is ~1,100. That is not "a weekend"; it is because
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
  (`connectors/fsspec/dropbox.py`, 233 lines). Full `ls` listing. **No Dropbox
  cursor, no `/files/list_folder/continue`, no longpoll, no webhook.** Identity
  is `uuid5(path)`. Its own `content_hash` is demoted to `metadata.version`.
- **SharePoint:** a real, invested connector (`connectors/sharepoint.py`, ~1,100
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

---

## 2. Airbyte

Evaluated as a **connector-framework model**, per brief. Read from
`airbytehq/airbyte` @ main and `airbytehq/airbyte-python-cdk` @ main (the Python
CDK lives in its own repo now).

### 2.1 A — IDENTITY (file-based streams)

Airbyte's abstraction for a document source is the **file-based CDK**
(`airbyte_cdk/sources/file_based/`). Its unit of identity is
`RemoteFile` (`file_based/remote_file.py`):

```python
class RemoteFile(BaseModel):
    uri: str
    last_modified: datetime
    mime_type: Optional[str] = None
```

That is the whole model. **`uri` is the identity.** There is no ID, no hash. A
richer `UploadableRemoteFile` subclass does add an optional `id`, `created_at`,
`updated_at` — but see below for whether connectors populate it.

Every record emitted gets two synthetic columns
(`file_based/stream/default_file_based_stream.py:65-69`):

```python
ab_last_mod_col = "_ab_source_file_last_modified"
ab_file_name_col = "_ab_source_file_url"
```

and `transform_record` sets `record[self.ab_file_name_col] = file.uri`
(`default_file_based_stream.py:139-144`).

For **document** streams (the "Document File Type Format" that extracts text
from PDF/DOCX — Airbyte's direct analogue to our extraction step), the
auto-selected primary key is `document_key`
(`file_based/file_types/unstructured_parser.py:126-132`, docstring: "Return the
document_key field as the primary key… pre-select the document key column as the
primary key"), and `document_key` is assigned as:

```python
"document_key": file.uri,          # unstructured_parser.py:179, :191
```

**The primary key of a document in Airbyte is its file path.** A1 answered.

**A2 RENAME / A3 MOVE / A4 FOLDER-RENAME.** All three are the same operation to
Airbyte and all three fail identically. The incremental cursor
(`file_based/stream/cursor/default_file_based_cursor.py`) keeps state as
`{"history": {uri: last_modified_string}}` and decides work with:

```python
def _should_sync_file(self, file, logger):
    if file.uri in self._file_to_datetime_history:
        ...
        return file.last_modified > updated_at_from_history
    ...
    # The file is not in the history and the history is complete.
    # We know we need to sync the file
    return True
```

A renamed file's `uri` is not in history ⇒ **synced as a brand-new file**:
re-downloaded, re-parsed, re-extracted, and inserted in the destination under a
new `document_key` primary key. The old `document_key` row is **not** deleted —
incremental-dedup dedups *within* a primary key, and this is a different primary
key. Renaming one file therefore doubles its footprint. Folder rename does this
to every file under it at once. Derived work retained: **none**.

Worth noting how close they came: `UploadableRemoteFile` has an `id` field, and
Microsoft Graph returns a stable item ID for every drive item. The SharePoint
connector's own model
(`airbyte-integrations/connectors/source-microsoft-sharepoint/source_microsoft_sharepoint/utils.py:30-33`)
is:

```python
class MicrosoftSharePointRemoteFile(RemoteFile):
    download_url: str
    created_at: datetime
```

No `id`. It reads `child['id']` from the Graph response only to build the next
`/children` URL (`stream_reader.py:205`) and throws it away. The stable
identifier is in hand and discarded, exactly as in unstructured-ingest's Dropbox
connector.

**A5 DELETE→RESTORE.** No deletion detection, and this one is architecturally
galling: the cursor *holds the answer*. `history` is the set of URIs seen in
prior syncs; the listing is the set present now; the difference is the deletions.
`get_files_to_sync()` iterates `all_files` and yields those needing sync — it
never computes the reverse set. Airbyte's own docs list no deletion story for
file sources. Restore is indistinguishable from creation.

Deletions *are* handled for **database CDC** sources, via
`_ab_cdc_deleted_at` (`docs/platform/understanding-airbyte/cdc.md:20`), and the
destination's typing-and-deduping drops the row: "The final table will not show
the records whose most recent entry has been deleted, as denoted by
_ab_cdc_deleted_at" (`cdc.md:29`). That is a **hard delete, not a tombstone** —
derived state is destroyed, and it only exists where a WAL exists. No filesystem
source has it.

**A6 DUPLICATE.** No content hashing anywhere in the file-based CDK. Two paths
with identical bytes are two rows, parsed twice. Cross-source reuse is
impossible: state is per-connection (source+destination+catalog), so two
connections over the same bytes share nothing.

### 2.2 B — SYNC / INCREMENTAL

**B1.** Five modes, documented in
`docs/platform/using-airbyte/core-concepts/sync-modes/`: full-refresh-overwrite,
full-refresh-append, full-refresh-overwrite-deduped, incremental-append,
incremental-append+deduped. Mapped to documents: the only useful one is
incremental-append-deduped, whose dedup is *by primary key* = by path. So the
mode taxonomy is orthogonal to our problem — it dedups rows sharing an identity,
and identity is the thing that is broken.

**B2. State.** A JSON state blob per stream, persisted by the platform (Postgres)
and handed back to the connector on the next sync. For file streams the blob is
`{"history": {uri: mtime}, "_ab_source_file_last_modified": "<mtime>_<uri>"}`
(`default_file_based_cursor.py:get_state`). Two hard limits worth quoting:

```python
DEFAULT_DAYS_TO_SYNC_IF_HISTORY_IS_FULL = 3
DEFAULT_MAX_HISTORY_SIZE = 10_000
```

Past **10,000 files** the history evicts its oldest entry per new file, and the
cursor logs: *"The state history is full. This sync and future syncs won't be
able to use the history to filter out duplicate files. It will instead use the
time window of {3 days} to filter out files."* Beyond 10k documents Airbyte's
incremental correctness degrades to a 3-day mtime window heuristic. Our target
corpora are larger than 10k files. This is a disqualifying limit, independent of
identity.

Also note the decision predicate is `file.last_modified > history[uri]` —
**mtime, not hash.** Same failure mode as unstructured-ingest: mtime churn
causes needless full reprocessing; byte changes that don't move mtime are
silently missed.

**B3. Deletions.** For files: not handled (see A5). For DB CDC: hard delete via
`_ab_cdc_deleted_at`. Documented limitations confirm the fragility:
`TRUNCATE`/`ALTER` changes never appear (`cdc.md:26`).

**B4. Push/webhook.** No. Airbyte is pull-only on a schedule
(`core-concepts/sync-schedules.md`). Even for SharePoint, where a Graph
subscription is available, the connector recurses `/children`
(`stream_reader.py:202-234`) — full enumeration every sync, no `/delta`.

### 2.3 C — HISTORY

- **C1 Location history:** none. Path is the key, not an attribute of a thing.
- **C2 Version history:** *available as a side effect* — incremental-append
  keeps every version of a row, and typing-and-deduping keeps a raw
  `_airbyte_raw_*` table. But it is versioning of a *path*, so a rename starts a
  new lineage. Useful pattern, wrong anchor.
- **C3 Tombstones:** no. Hard delete on CDC; nothing at all for files.

### 2.4 D — ARCHITECTURE

**D1. Content-addressed derived work?** No. There is no derived work — Airbyte
moves bytes and (optionally) parses them once, per connection. The one parsing
step it has (`unstructured_parser`) runs inline per sync, uncached.

**D2. Connector interface — the genuinely valuable part.** Airbyte's real
contribution is the **protocol**, not the code: a connector is a process
speaking newline-delimited JSON on stdout with five commands (`spec`, `check`,
`discover`, `read`, and `write` for destinations), emitting typed
`AirbyteMessage`s (`RECORD`, `STATE`, `LOG`, `TRACE`, `CATALOG`). Consequences
worth copying:

- **State is opaque to the platform.** The connector owns the shape of its
  cursor; the platform only stores and replays the blob. This is exactly the
  right split for our `list_changes(cursor)` — the platform must never
  interpret a Dropbox cursor or a Graph `deltaLink`.
- **State as a checkpoint stream, not a final value.** `STATE` messages are
  emitted *during* a read, and the platform commits state only after the
  corresponding records are durably written — so a crash mid-sync resumes rather
  than restarts. We need this: our `ChangeBatch` cursor must only advance after
  the identity engine has committed the batch. (Note the operational cost:
  s3.md:372 records a fix to "throttle per-slice state-message emission to once
  every 10 minutes to prevent the orchestrator's state buffer OOMing on streams
  with many files" — checkpoint granularity is a real tuning problem.)
- **`check` as a separate command** — the same idea as unstructured's
  `precheck()`. Two independent frameworks both landed on it; we should have it.
- **`discover` returning a catalog with declared `supported_sync_modes`,
  `source_defined_cursor`, `source_defined_primary_key`** — a machine-readable
  capability declaration per stream. This is the strongest validation of our
  capability model (VISION §5): Airbyte reached the same conclusion, that
  provider asymmetry must be *declared data*, not code branches.
- **Process isolation via Docker** — connectors can be any language and can't
  corrupt the platform. Real benefit; heavy operationally.
- **Low-code YAML connectors** (`docs/platform/connector-development/config-based/`)
  for REST APIs. Not applicable to file providers, whose paging/auth/streaming
  never fits a declarative template — the SharePoint connector is hand-written
  Python for this reason.

Cost of a new file source in Airbyte: subclass `AbstractFileBasedStreamReader`
(`get_matching_files`, `open_file`, `upload`) + a `RemoteFile` subclass + a spec
+ metadata.yaml + acceptance tests. The SharePoint `stream_reader.py` is ~520
lines. Comparable to unstructured's ~840–1100, and the file-based CDK does
absorb the cursor/parsing/schema machinery — a good argument for our own
shared-base-class approach.

**D3. Operational shape.** A **platform**: Postgres, temporal/orchestrator,
worker pods, a web server, connector containers. Self-hosting is
Kubernetes-or-abandon-hope. Enormously heavier than what we need, for a job
(row replication into a warehouse) that is not ours.

### 2.5 E — PRACTICALITIES

**E1. License — this is worse than commonly believed.** The repo root `LICENSE`
is **Elastic License 2.0**, with the operative clause: *"You may not provide the
software to third parties as a hosted or managed service"* and *"You may not
move, change, disable, or circumvent the license key functionality."* And the
connectors are not the permissive escape hatch people assume — counting
`license:` across `airbyte-integrations/connectors/*/metadata.yaml`:

```
 671   license: ELv2
   9   license: MIT
   6   license: Elv2   (case typo, still ELv2)
```

**677 of 686 connectors are ELv2**, including
`source-microsoft-sharepoint` (`metadata.yaml`: `license: ELv2`,
`supportLevel: community`). Vendoring Airbyte connector code into a product we
might ever host for others is a licensing problem, not a licensing footnote.
This alone rules out lifting their connector implementations, though the
*protocol design* is an idea and ideas are not licensed.

**E2. Dropbox and SharePoint.**
- **Dropbox: does not exist.** `ls docs/integrations/sources/ | grep -i dropbox`
  returns only `dropbox-sign.md` — the e-signature product, not Dropbox storage.
  For one of our two primary providers, Airbyte offers nothing.
- **SharePoint:** exists (`source-microsoft-sharepoint`, v0.10.4,
  `supportsFileTransfer: true`, community support level), and does **not** use
  Graph delta — recursive `/children` enumeration
  (`stream_reader.py:186-240`). Same blind spot as unstructured-ingest, in a
  completely separate codebase. Both major OSS document-ingest frameworks
  ignore the one API that reports moves and deletes.
- File transfer ("Copy raw files") is supported by only five sources total —
  Zendesk Support, S3, SharePoint, Google Drive, SFTP Bulk
  (`docs/platform/using-airbyte/sync-files-and-records.md`) — with a **1.5 GB
  per-file cap** (`delivery-methods.md`) and exactly one destination (S3).

**E3. Search evidence.**
- `_ab_cdc_deleted_at`: exists, DB-CDC only; hard delete, documented at
  `cdc.md:20,29`.
- Deletion for file sources: 0 mechanisms. `DefaultFileBasedCursor` has the
  data and no code path.
- `rename`/`move` as concepts in the file-based CDK: 0 hits.
- `DEFAULT_MAX_HISTORY_SIZE = 10_000` — the hard ceiling on incremental
  correctness.
- Content hash for change detection in `file_based/`: 0 hits. mtime only.

### 2.6 Verdict on Airbyte

**Durable document identity: NO**, and it is further away than
unstructured-ingest — the primary key of a document *is* the URI, by explicit
design decision in `unstructured_parser.py:126-132`. Its incremental machinery
caps out at 10k files. Its license makes the code unusable to us. Its
*protocol* is the best-designed thing in this review and is what we should learn
from.

---

## 3. Nango

The surprise of this review. Nango is not document-oriented at all — it is an
OAuth + sync platform for SaaS APIs — but its **record layer** independently
arrived at three of our primitives. Read from `NangoHQ/nango` @ main.

### 3.1 A — IDENTITY

`packages/records/lib/types.ts:10-22`:

```ts
export interface FormattedRecord {
    id: string;
    external_id: string;
    json: RecordData;
    data_hash: string;
    connection_id: number;
    model: string;
    sync_id: string;
    sync_job_id: number;
    created_at?: Date;
    updated_at?: Date;
    deleted_at?: Date | null;
}
```

Three separate fields where the other two tools have one:

**A1.** `external_id` is the provider's ID (whatever the sync script puts in
`datum.id`). `id` is a **platform surrogate**, derived deterministically
(`packages/records/lib/helpers/format.ts`):

```ts
// hashing unique composite key (connection, model, external_id)
// to generate stable record ids across script executions
const stableId = (unencryptedData) => {
    const namespace = uuid.v5(`${connectionId}${model}`, uuid.NIL);
    return uuid.v5(`${connectionId}${model}${unencryptedData.id}`, namespace);
};
```

and `data_hash = md5(JSON.stringify(datum))` is a **content hash used for change
detection**, kept separately from identity. That separation — *identity here,
content fingerprint there* — is exactly our P3 (object changed vs bytes
changed), and neither unstructured-ingest nor Airbyte has it.

**A2/A3/A4 RENAME / MOVE / FOLDER-RENAME.** Would work correctly *if a sync
script used a stable provider ID as `datum.id`* — a Dropbox file `id:...` or a
Graph item ID. Then a rename changes `data_hash` (because the JSON payload
changed), yielding `status: 'changed'`, with `id` and `external_id` unchanged and
`first_seen_at` preserved. The record survives.

But this is only *half* of what we need, and the missing half is decisive:
Nango stores **records, not derived artifacts**. The record survives a rename;
there is no extraction, no chunking, no embedding, and therefore nothing
expensive whose retention is at stake. A record is cheap to re-fetch by
definition. Also, path/location history is not modelled — the path would be
just another JSON field whose old value is overwritten, and a rename registers
as an undifferentiated `'changed'`. Nango cannot tell "renamed" from "edited",
which is precisely the distinction our identity engine exists to make.

And the whole thing is **scoped to a connection**: `stableId` mixes in
`connectionId`, and every query is `WHERE connection_id = ? AND model = ?`.
Cross-source or cross-credential identity — the same document reached via two
integrations — is impossible by construction. That is our "Duplicate → link,
reuse processing" row, unavailable.

**A5 DELETE→RESTORE.** The best in the category, and worth reading closely.
Deletions are **soft** (`deleted_at`), and reconciliation is
**generation-based**: `deleteOutdatedRecords`
(`packages/records/lib/stores/postgres/postgres.ts:1371`, comment: *"Mark all
non-deleted records from previous generations as deleted"*) anti-joins the live
records against a `records_seen` table of IDs observed at
`generation >= :generation` and sets `deleted_at = current_timestamp(6)` on the
misses (`postgres.ts:1440-1487`). Enabling this is a declared per-sync flag,
`track_deletes: boolean` (`packages/types/lib/nangoYaml/index.ts:23,55,112`).

That is our design rule 7 (reconciliation scans always) and rule 9 (deletions
are tombstones) implemented in production SQL, batched non-atomically for
scale (comment at `postgres.ts:1395-1400`: *"deletion is intentionally not
atomic. Each batch is its own transaction so that long-running deletes (e.g.
millions of records) don't hold a single DB connection"*).

**Restore is modelled explicitly.** The upsert computes a status
(`postgres.ts:645-648`):

```sql
WHEN r.deleted_at IS NOT NULL AND incoming.deleted_at IS NULL THEN 'undeleted'
WHEN r.deleted_at IS NULL AND incoming.deleted_at IS NOT NULL THEN 'deleted'
WHEN incoming.data_hash IS DISTINCT FROM r.data_hash THEN 'changed'
ELSE 'unchanged'
```

`'undeleted'` is our Restore event. A reappearing record reactivates with its
`first_seen_at` intact — the exact semantics of our tombstone design. Nango is
the only tool in this review that models it.

Caveat: `pruned_at` exists alongside `deleted_at` (migration
`20251215191200_records_pruned_at.ts`), i.e. the JSON payload is eventually
dropped for space while the row is kept. So the tombstone is durable but the
content is not — a retention design we will also need, and a hint that "never
delete anything" needs a pruning story.

**A6 DUPLICATE.** `data_hash` exists but is used only as a change detector
within a single `(connection, model, external_id)`. It is never an index or a
join key, so identical content at two external_ids is stored and processed
twice. Content-addressing for *reuse* is absent. Also `md5` — fine as a change
detector, not something to copy for a content-addressed store.

### 3.2 B — SYNC / INCREMENTAL

**B1.** `SyncTypeLiteral = 'incremental' | 'full'`
(`packages/types/lib/nangoYaml/index.ts:7`), orthogonal to
`track_deletes: boolean`. Two knobs, and the combination that matters — full
listing + track_deletes — is exactly the reconciliation pass we need for
providers with no change feed.

**B2. State.** Postgres. Two things: an opaque per-sync cursor/metadata the
script manages itself (`nango.getMetadata()` / `setMetadata`), and the platform's
own `records` + `records_seen` tables (partitioned; `records_seen_<suffix>`
partitions created and dropped dynamically, `postgres.ts:135-195`). Unlike
Airbyte's 10k-entry JSON blob, this is a real database and it scales — the
`records_seen` anti-join is written with explicit query-plan reasoning about
millions of rows (`postgres.ts:1440-1450`).

**B3. Deletions.** Two paths, both first-class: explicit `nango.batchDelete()`
from a script that *knows* about a deletion (`packages/runner-sdk/lib/function.ts:122`),
and the generation sweep for sources that only support listing. Both produce
tombstones, not hard deletes. This is the correct design and we should mirror it.

**B4. Push/webhook.** Yes, and substantial: `packages/server/lib/webhook/` has
per-provider routing modules (`google-drive-webhook-routing.ts`,
`gmail-webhook-routing.ts`, `github-app-webhook-routing.ts`,
`microsoft-teams-webhook-routing.ts`, ~40 in total) that receive a provider
webhook, resolve it to a connection, and trigger a sync. The only tool here with
real push support. Notably **no Dropbox, SharePoint, or OneDrive webhook
routing** exists — only `microsoft-teams` and `microsoft-client-credentials`.

### 3.3 C — HISTORY

- **C1 Location history:** no — no path concept; a location would be an
  overwritten JSON field.
- **C2 Version history:** no. The row is updated in place; `data_hash` moves,
  the previous `json` is gone. `first_seen_at` / `last_modified_at` /
  `last_action` (`types.ts:44-50`) give you *that* it changed, never *what it
  was*.
- **C3 Tombstones:** **yes**, the only real ones in this review. `deleted_at`
  soft delete + `'undeleted'` restore + `pruned_at` for eventual content
  reclamation. `last_action: 'ADDED' | 'UPDATED' | 'DELETED'` is exposed to API
  consumers, and `_nango_metadata` carries `deleted_at` / `pruned_at` /
  `first_seen_at` per record — so downstream systems can see tombstones.

### 3.4 D — ARCHITECTURE

**D1. Content-addressed derived work?** Not applicable — no derived work. `json`
is the payload as fetched.

**D2. Connector interface — a different model worth understanding.** Nango does
not ship connectors in the Airbyte sense. It ships:

1. `packages/providers/providers.yaml` — a single 27,392-line declarative catalogue
   of **auth** for hundreds of providers (`dropbox:` at line 7073, `one-drive:`
   at 16105, `microsoft-teams:` at 14245): OAuth URLs, scopes, token refresh,
   base URLs, proxy config, rate limits. Auth is *data*, not code.
2. A tiny script SDK: `batchSave`, `batchUpdate`, `batchDelete`, typed by Zod
   models (`packages/runner-sdk/lib/function.ts:120-122`), plus
   `nango.get/post/...` proxied through the platform (which injects and refreshes
   credentials) and `getMetadata`/`setMetadata` for the cursor.
3. You write the sync logic yourself, in ~50 lines of TypeScript.

The lesson: **the connector is 90% auth-and-transport boilerplate, and that part
is declarable in YAML.** For our Layer 1, factoring OAuth/refresh/rate-limit/
retry/pagination into a declarative provider descriptor plus a thin
`list_changes` script is a strictly better shape than unstructured's 840-line
per-connector class or Airbyte's 520-line stream reader. This is the single most
transferable design idea in the review.

**D3. Operational shape.** A **platform**, and a big one: ~38 packages
(`server`, `jobs`, `orchestrator`, `scheduler`, `runner`, `records`, `logs`,
`persist`, `webhooks`, `kms`, `keystore`, Postgres + ClickHouse + Redis,
`Dockerfile.self_hosted`). Self-hostable but heavy.

### 3.5 E — PRACTICALITIES

**E1. License:** **Elastic License 2.0** (`LICENSE`, `LICENSE_SHORT`:
"Copyright (c) 2023 Nango Inc"). Same "no hosted or managed service" and
"no circumventing the license key" restrictions as Airbyte. Code is not liftable
for anything we might host. Healthy and very actively developed (migrations
dated 2026-04).

**E2. Dropbox / SharePoint:** present as **auth providers only** (`dropbox:`,
`one-drive:`, `microsoft-teams:` in `providers.yaml`). There is no
document/file/blob model anywhere — `FormattedRecord.json` is a JSON payload, and
the record store encrypts and size-accounts JSON, not bytes. Using Nango for
documents means writing the entire document pipeline yourself and storing bytes
elsewhere.

**E3. Search evidence:**
- `deleted_at`: ~15 code paths in `packages/records` alone; a real first-class
  concept.
- `'undeleted'` status: `postgres.ts:645` — restore modelled.
- `track_deletes`: declared flag in 6 type definitions — deletion tracking is a
  *capability*, per sync.
- `data_hash`: change detection only; 0 uses as a reuse/dedup key.
- location/path/rename/move history: 0 hits. No such concept.

### 3.6 Verdict on Nango

**Durable document identity: PARTIALLY — for records, not documents.** It has
the surrogate-ID + content-hash + tombstone + restore triangle, which is more
than either document tool. It has no path, no location history, no versions, no
bytes, no derived artifacts, and no cross-connection identity. It is the right
*skeleton* attached to the wrong *domain*, under a license we cannot use.

---

## 4. Singer / Meltano

Evaluated as a connector-framework model only. Read from the Singer spec and
`meltano/sdk` @ main (Apache-2.0 — `LICENSE`, the only permissive license in
this group besides Unstructured).

**A1–A6 IDENTITY.** Singer's identity is `key_properties` in the SCHEMA message:
*"A list of strings indicating which properties make up the primary key for this
stream."* It is whatever the tap author declares — for a file-based tap, the
path. Nothing in the spec or SDK relates identity to content. `primary_keys` in
`singer_sdk/streams/core.py:522-533` is a plain per-stream list passed straight
into the SCHEMA message (`core.py:249`, `core.py:615`). Rename/move/folder-rename
all produce a new primary key and a new row. No content hash, no dedup, no
location or version history. Every test fails.

**B1.** Three replication methods (Meltano docs, `guide/integration`):
`LOG_BASED`, `INCREMENTAL` (a "replication key", i.e. an `updated_at` or
increasing id), `FULL_TABLE`. Meltano's own documentation states plainly that
key-based incremental identifies records *"inserted or updated (but not
deleted)"*, and that only log-based replication captures deletions — which
requires a database WAL and so **cannot exist for any file provider**.

**B2. State.** Singer's own words: *"The semantics of a STATE value are not part
of the specification."* The tap emits an opaque JSON blob, the runner persists
it in a state backend (Meltano: a state ID derived from
extractor+loader+environment) and replays it. Same opaque-cursor design as
Airbyte, and the right one.

**B3. Deletions.** The Singer spec **contains no mechanism for deletions,
tombstones, or record removal** — none. `_sdc_deleted_at` is an ad-hoc
convention some taps adopt; grepping `meltano/sdk`'s `singer_sdk/` for deletion
primitives returns nothing but docstrings about skipping child records whose
parent was deleted (`streams/core.py:1395,1468`). The framework has no opinion.

**B4.** No push/webhook concept. Taps are batch processes; Meltano schedules
them (Airflow/Dagster/cron).

**C1/C2/C3.** No location history, no version history, no tombstones. Versioning
is a *target*'s choice (append vs upsert), not the framework's.

**D1.** No derived work at all; Singer moves rows.

**D2. The interface — the cleanest of the four, and the most stealable.** A tap
is a process that prints newline-delimited JSON: `SCHEMA`, `RECORD`, `STATE`
(three types, "any message `type` is permitted, and `type`s are interpreted
case-insensitively"). That is the entire contract. The Meltano SDK then reduces
a new tap to subclassing `Stream`/`RESTStream` and declaring `schema`,
`primary_keys`, `replication_key`, and a `get_records()` generator — genuinely
tens of lines. The lesson for us is the *narrowness*: three message types and an
opaque cursor bought a thousand-connector ecosystem. Our six-method connector
contract is in the same spirit; the risk is that six methods with rich return
types is already wider than Singer's three messages, and every widening is a
tax on every future connector.

**D3.** A **spec + SDK + CLI orchestrator**. Meltano is the lightest operational
shape in this review: `meltano.yml`, a state backend, and processes. Closest to
what we want to be.

**E1.** Apache-2.0 (`meltano/sdk`). Healthy; note Singer the *spec* has been
effectively unmaintained for years, with the Meltano SDK becoming the de facto
standard.

**E2. Dropbox / SharePoint:** community taps of highly variable quality
(`tap-dropbox`, `tap-sharepoint` variants on the Meltano Hub); none is a
maintained, delta-aware document connector. Nothing to reuse.

**F.** **Durable document identity: NO.** Not attempted; deletions explicitly
out of scope. Value to us is purely the interface-minimalism lesson.

---

## 5. Fivetran (comparison baseline)

Closed-source SaaS; evaluated from vendor docs, included because its deletion and
history semantics are the industry's best-articulated and set the bar.

**A1.** Primary key declared per table by the connector. For file connectors, the
file path. No content identity.

**A2–A4.** Rename/move ⇒ new primary key ⇒ new row, old row eventually
soft-deleted by the reconciliation pass. So a rename appears in the destination
as **delete + insert** — correct-ish bookkeeping, total loss of continuity, and
no way to know the two rows are the same thing.

**A5. DELETE→RESTORE — the one thing to copy.** Soft delete is the *default*:
Fivetran adds `_fivetran_deleted` (BOOLEAN) and, per its docs, *"marks rows as
deleted in the destination after they are deleted in the source"* rather than
removing them. And critically: **if a deleted record reappears in the source, the
flag is set back to FALSE with an updated timestamp** — restore, handled, by
default, in a mainstream commercial product. This is our tombstone-plus-restore
semantics, validated as the correct default by the market leader. Also note the
documented hazard for keyless tables: on a change, soft-delete mode emits INSERT
then DELETE, so *"the `_fivetran_synced` timestamp value for the most recent old
version… is always greater than that for the new version"* — a real ordering
trap to avoid in our own event stream.

**C2. Version history — History Mode** is SCD Type 2: `_fivetran_active`
(BOOLEAN), `_fivetran_start`, `_fivetran_end`, *"recording every version of each
record in the source table"*. Limitations worth internalising: it needs a
monotonically increasing timestamp column, it *"cannot capture intermediate
changes if syncs don't run frequently enough"*, and history only begins when the
mode is enabled. Our `document_versions` will hit all three; the third
(backfill is impossible) is why version history must be on from day one.

**A6/D1.** No content hashing, no dedup across sources, no derived work.
Fivetran moves rows into a warehouse. It does not extract, chunk, or embed.

**B/D3/E1.** Closed SaaS only. Not self-hostable. Priced per Monthly Active Row —
a pricing model that is actively hostile to document corpora, where one file
becomes hundreds of chunk rows.

**F. Durable document identity: NO.** Best-in-class *deletion* semantics
(tombstone + automatic restore) on top of path-based identity, in a product that
does no document processing and cannot be self-hosted.

---

## 6. F — VERDICT

### F1. Does any of these solve durable document identity?

| | Stable ID across rename/move | Content-addressed derived work | Deletion → tombstone | Restore | Location history | Version history | Cross-source dedup |
|---|---|---|---|---|---|---|---|
| **unstructured-ingest** | Only where the provider gives one (SharePoint/GDrive yes, **Dropbox/S3/SFTP no**) | **No** — keyed on `identifier + config`, and `element_id` is salted with `filename` | **No** (0 hits) | No | No | No | No |
| **Airbyte** | **No** — PK *is* the URI | No | Files: no. DB CDC: hard delete | No | No | Path-scoped only | No |
| **Nango** | Yes (surrogate `id` from `external_id`) | n/a (no derived work) | **Yes** (`deleted_at` + generation anti-join) | **Yes** (`'undeleted'`) | No | No | **No** (connection-scoped) |
| **Singer/Meltano** | No | No | **No** (absent from the spec) | No | No | No | No |
| **Fivetran** | No | No | **Yes** (`_fivetran_deleted`) | **Yes** | No | Yes (SCD2, History Mode) | No |

**Answer: NO.** No tool has more than three of seven columns, and **no tool has a
single one of the three columns that define our thesis** — content-addressed
reusable derived work, location history, and cross-source dedup are 0-for-5.

The three strongest pieces of evidence, in order:

1. **`unstructured/documents/elements.py:789-802`** — `element_id =
   sha256(filename + text + page_number + sequence)`. The most
   document-native tool in the category makes the filename part of the identity
   of every derived element. Renaming a file changes the ID of everything derived
   from it. This is not a missing feature; it is the opposite architecture,
   at the bottom of the stack, and it would have to be fixed in a different repo.

2. **`airbyte_cdk/sources/file_based/file_types/unstructured_parser.py:126-132,179`**
   — the primary key of a document is `file.uri`, chosen deliberately and
   documented as a convenience ("pre-select the document key column as the
   primary key"). Airbyte's entire dedup machinery then faithfully dedups by
   path.

3. **Both frameworks discard the stable ID they already hold.** unstructured's
   Dropbox connector reads Dropbox's `content_hash` and files it as a display
   `version` (`connectors/fsspec/dropbox.py:177`) while identity stays
   `uuid5(path)`. Airbyte's SharePoint connector reads Graph's `child['id']`,
   uses it to build the next URL, and drops it
   (`stream_reader.py:205`; `MicrosoftSharePointRemoteFile` has no `id` field).
   Neither is resource-constrained — they are not trying to solve this problem.

Corollaries that independently disqualify each as a substitute:
- **Neither document framework uses a provider change feed.** Both recurse Graph
  `/children` instead of `/delta`; neither uses the Dropbox cursor or longpoll.
  So neither can *observe* a move or a delete even in principle — the API call
  that would report them is never made. Our Layer 1 capability model exists
  precisely because these feeds differ per provider; both frameworks resolved
  that asymmetry by ignoring all of them.
- **Airbyte's incremental state caps at 10,000 files** and then degrades to a
  3-day mtime window (`DEFAULT_MAX_HISTORY_SIZE`,
  `DEFAULT_DAYS_TO_SYNC_IF_HISTORY_IS_FULL` in
  `default_file_based_cursor.py:18-19`).
- **Change detection is mtime everywhere.** unstructured-ingest
  (`steps/download.py:54-59`), Airbyte (`_should_sync_file`), Meltano
  (replication key). Only Nango compares a content hash — and it is md5 of a JSON
  payload, for change detection, never for reuse.

**Our project is not redundant.** The specific claim to make is narrower and more
defensible than "nobody does ingestion": *every one of these systems anchors
derived work to a mutable locator, and none of them keeps a history of where a
thing has been.* That is one design decision, made the same wrong way five
times, and inverting it is the product.

### F2. Should we use one instead of building? As Layer 1 or Layer 3?

**Instead of building: no.** Every candidate would require us to build the
identity engine, the registry, location history, versions, tombstones, and the
content-addressed artifact store on top — i.e. all of Layer 2 and the membrane,
which is the entire product — while inheriting a path-keyed record model that
actively fights it.

**As Layer 1 (connectors): no, but with a real cost admitted.**
- Airbyte and Nango are **ELv2** (677/686 Airbyte connectors carry
  `license: ELv2`; Nango's root LICENSE). We cannot vendor that code into
  anything we might host for a third party. That is a hard stop, not a
  preference.
- unstructured-ingest is Apache-2.0 and *could* be vendored, and it has the
  broadest document-connector set (Dropbox, SharePoint, GDrive, Confluence, S3,
  SFTP, Box, Notion, Jira…). But its `Indexer` yields a full listing with no
  cursor, no delta, and no deletion signal — it cannot produce our
  `ChangeBatch`/`SourceDeletion` contract. Adopting it means rewriting the
  indexer of every connector we care about, at which point we have kept only the
  auth/transport plumbing.
- What *is* worth harvesting from unstructured-ingest, file by file, under
  Apache-2.0: the auth/transport/retry plumbing in `sharepoint.py` (Graph
  `$batch`, `Retry-After` parsing, backoff — ~200 lines of hard-won
  rate-limit handling), and its permission-normalisation mapping. Take the
  plumbing, not the indexer.
- **Neither has a Dropbox delta implementation and Airbyte has no Dropbox
  connector at all.** Dropbox is our Tier-1 provider *because* it has cursor +
  longpoll + `content_hash` — three primitives no tool here uses. There is
  nothing to adopt; this connector is ours to write, and it is the one that
  proves the thesis.

**As Layer 3 (processing): the only genuinely tempting option, and still no —
with one exception.** `unstructured` (the partitioner) is Apache-2.0 and good at
turning PDF/DOCX/PPTX into typed elements, which is real work we would rather not
redo. But adopt the **library**, not the **pipeline**: call
`unstructured.partition` (or Docling) from inside our own processor plugin, keyed
on `content_hash + processor + version + config`, and discard
`unstructured_ingest`'s pipeline, its `FileData`, its work-dir cache, and its
destination uploaders entirely. Two cautions if we do: set
`unique_element_ids=False` (the default is `uuid.uuid4()` per run —
`elements.py:805-808`) and **normalise `metadata.filename` to a constant before
partitioning**, or `id_to_hash` will make our element IDs path-dependent, which
is the exact bug we exist to prevent. That single line is the whole review in
miniature.

### F3. What to steal from their connector-framework design

Ranked by value to us.

1. **Nango: auth and transport are data, not code.** `providers.yaml` — one
   declarative catalogue of OAuth endpoints, scopes, refresh behaviour, base
   URLs, rate limits, retry policy — with a thin script per sync. Our
   "connectors are cheap to write" claim (architecture.md §1) will not survive
   contact with OAuth unless we do this. Adding a provider should mean *a YAML
   block plus a `list_changes` implementation*, not an 840-line class.
2. **Airbyte/Singer: the cursor is opaque to the platform, and it is a
   checkpoint stream, not a return value.** We must never interpret a Dropbox
   cursor or a Graph `deltaLink`; and `list_changes` should emit interleaved
   `(batch, cursor)` checkpoints that the platform commits **only after** the
   identity engine has durably applied the batch. This gives resumability on a
   million-file initial scan. Watch the granularity (Airbyte had to throttle
   state emission to once per 10 minutes to stop OOMing the orchestrator —
   `docs/integrations/sources/s3.md:372`).
3. **Nango: `track_deletes` as a declared per-source capability, backed by a
   generation-based anti-join reconciliation sweep.** Our capability model
   should carry exactly this flag, and the sweep in
   `postgres.ts:1440-1490` is the reference implementation for
   "reconciliation scan → tombstone" at scale, including the deliberate
   non-atomicity across batches.
4. **Nango: `'undeleted'` as an explicit status.** Compute the transition class
   (`added | changed | unchanged | deleted | undeleted`) in one place, from a
   comparison of stored vs incoming state, and emit it as an event. Our identity
   engine's resolution table is the same shape, one axis richer (we add
   `renamed`/`moved`/`duplicate`). Steal the shape.
5. **Airbyte's `discover` and unstructured's `precheck()`, merged.** A connector
   must be able to (a) declare its capabilities as machine-readable data and (b)
   validate credentials and permissions fast, before any listing. Add
   `precheck()` to our six-method contract — two independent frameworks
   converged on it, which is the strongest possible signal for a method that
   looks optional.
6. **unstructured-ingest: separate `Indexer` from `Downloader`, with separate
   configs**, and make listing a generator. Validates our `list_changes` /
   `get_content` split, and the generator discipline is what keeps memory flat
   on a 500k-file share.
7. **unstructured-ingest: `AccessConfig` as a distinct secrets-bearing model**
   that is redacted in every log and serialisation. Cheap, and the alternative
   is a credential in a debug log.
8. **unstructured-ingest: the cache-key *chain*** — `partition` keyed only on
   partition config, `chunk` keyed on the partition output plus chunk config,
   `embed` on the chunk output plus embed config. Change the chunker, re-chunk
   without re-OCR. This is the artifact-reuse gradient we want; we differ only
   in anchoring the chain to `content_hash` instead of `identifier`, and in
   excluding `connection_config` from the key so that reuse crosses sources.
9. **Fivetran: soft delete with automatic restore as the *default*, and SCD2
   history that can never be backfilled.** Confirmation that tombstones are the
   commercially correct default rather than a purist flourish, and a warning that
   `document_versions` must be enabled from the first sync or that history is
   lost forever.
10. **Singer: keep the contract narrow.** Three message types and an opaque
    cursor built the largest connector ecosystem in the category. Every method we
    add to our six is a tax on every connector ever written. Six is already more
    than Singer needed; do not let it become nine.

### Residual risks to our position

Honesty requires naming what could still make us redundant:

- **Unstructured could fix this cheaply on ID-bearing providers.** Their
  identifier is already stable for SharePoint/GDrive; swapping the download-path
  key from `rel_path` to `identifier` and persisting the work dir would give them
  rename-survival for those providers in a small diff. What they could *not* do
  cheaply is content-addressed cross-source reuse, location history, tombstones,
  or the `element_id` filename salt (a different repo, a breaking change).
- **Nango's record layer is the right skeleton** and Nango is well funded. If
  they ever ship a first-class file/blob model with location history, the gap
  narrows sharply. ELv2 means we still could not use it, but the market position
  would change.
- **Our advantage is a design decision, not a moat.** It is defensible only if we
  ship the identity engine, the content-addressed artifact store, and location
  history *first* — the parts nobody else has — rather than spending the early
  effort on connectors and processors, which are the parts five other projects
  already do better than we will.
