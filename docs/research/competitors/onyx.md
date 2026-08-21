# Onyx (formerly Danswer) — adversarial evaluation vs. durable file identity

**Repo:** https://github.com/onyx-dot-app/onyx
**Commit examined:** `4a8ed76ccdbe563be562439f0b53b8a71299c33d` (2026-08-21) — shallow clone of `main`.
**Method:** source read of the cloned repo, plus docs and issue tracker. All file paths below are relative to the repo root.

---

## A. IDENTITY

### A1. Is there a durable document id independent of path/filename?

**Answer: there is a document id, but it is NOT a system-owned identity. It is a connector-chosen opaque string, and roughly half the connectors derive it from a path or a URL.**

The identity is a plain string primary key:

`backend/onyx/db/models.py:1097-1103`
```python
class Document(Base):
    __tablename__ = "document"
    # this should correspond to the ID of the document
    # (as is passed around in Onyx)
    id: Mapped[str] = mapped_column(NullFilteredString, primary_key=True)
```

There is no UUID, no surrogate key, no `provider_id` column, no `content_hash`-based identity column. The string the connector emits *is* the identity, forever. `backend/onyx/connectors/models.py:394-397`:

```python
class Document(DocumentBase):
    """Used for Onyx ingestion api, the ID is required"""
    id: str
    source: DocumentSource
```

Where the string comes from is **entirely up to each connector**, and the strategies are inconsistent:

| Connector | id expression | source file | Stable under rename/move? |
|---|---|---|---|
| Dropbox | `f"doc:{entry.id}"` (Dropbox `id:AbC…`) | `backend/onyx/connectors/dropbox/connector.py:107` | **Yes** (provider id) |
| SharePoint / OneDrive | `driveitem.id` (Graph driveItem id) | `backend/onyx/connectors/sharepoint/connector.py:1000`, `:1227` | **Yes** (provider id) |
| Box | `box_file_document_id(file.id)` | `backend/onyx/connectors/box/connector.py:495` | **Yes** |
| Egnyte | `f"egnyte-{file_metadata['entry_id']}"` | `backend/onyx/connectors/egnyte/connector.py:121` | **Yes** |
| Notion | `page.id` | `backend/onyx/connectors/notion/connector.py:965` | **Yes** |
| Google Drive | `onyx_document_id_from_drive_file(file)` — the **`webViewLink` URL**, query stripped | `backend/onyx/connectors/google_drive/doc_conversion.py:250-275`, `:991` | Yes *in practice* (link embeds the file id), but the identity is a URL, not the id |
| **S3 / GCS / Azure Blob / R2** | `f"{self.bucket_type}:{self.bucket_name}:{key}"` | `backend/onyx/connectors/blob/connector.py:465`, `:515`, `:566` | **NO — pure object key (path)** |
| **Confluence** | `id=page_url` from `build_confluence_document_id()` | `backend/onyx/connectors/confluence/connector.py:595`; `backend/onyx/connectors/confluence/utils.py:275-295` | **NO — page URL, which embeds space + title** |
| **Jira** | `id=page_url` | `backend/onyx/connectors/jira/connector.py:488` | NO — URL |
| **GitHub** | `id=pull_request.html_url` / `issue.html_url` | `backend/onyx/connectors/github/connector.py:358, 452, 537` | NO — URL (moves repo → new doc) |
| File upload | `onyx_metadata.document_id or f"FILE_CONNECTOR__{file_id}"` | `backend/onyx/connectors/file/connector.py:115` | N/A (file store id) |
| Ingestion API (no id given) | `"ingestion_api_" + make_url_compatible(semantic_identifier)` | `backend/onyx/connectors/models.py:405-410` | **NO — derived from the display name** |

The `Document.from_base` fallback is the clearest statement of the design's stance on identity:

`backend/onyx/connectors/models.py:404-410`
```python
id=(
    make_url_compatible(base.id)
    if base.id
    else "ingestion_api_" + make_url_compatible(base.semantic_identifier)
),
```
When Onyx has to invent an identity, it invents it **from the display name**. There is no content-hash identity anywhere in the schema.

**Verdict A1: PARTIAL — and only by accident of connector authorship, not by design.** Onyx has no identity layer. It has a `TEXT PRIMARY KEY` that connector authors fill in however they like. For blob storage (S3/GCS/Azure), Confluence, Jira and GitHub, the primary key is literally the path or URL.

### A2. THE RENAME TEST

Two separate questions: (a) does identity survive, (b) is derived work retained.

**(a) Identity.** Depends on the connector, per the table above. Dropbox/SharePoint/Box/Egnyte/Notion survive. **S3/GCS/Azure Blob do not** — renaming `reports/q3.pdf` to `reports/q3-final.pdf` produces id `s3:bucket:reports/q3-final.pdf`, a brand-new `document` row, with the old row left behind until a prune runs. **Confluence does not** — a page title change changes the webui URL, hence the id.

**(b) Derived work.** There is a change gate, but it is keyed to the document row, not to content. `backend/onyx/indexing/indexing_pipeline.py:340-408`:

```python
def get_docs_to_update(
    documents: list[Document],
    db_docs: list[DBDocument],
    ignore_timestamp_gate: bool = False,
    ignore_content_hash_gate: bool = False,
) -> _DocsToUpdateResult:
    ...
    # Gate 1: timestamp present and not advanced → skip without hashing
    if (not ignore_timestamp_gate and doc.doc_updated_at
        and doc.id in id_update_time_map and not timestamp_advanced):
        continue
    # Gate 2: hash-based skip when the timestamp hasn't advanced.
    content_hash = doc.content_hash()
    if not timestamp_advanced and not ignore_content_hash_gate:
        db_doc = id_to_db_doc_map.get(doc.id)
        if db_doc and db_doc.content_hash == content_hash:
            logger.debug("Skipping document %r — content hash unchanged", doc.id)
            continue
```

Note `id_to_db_doc_map.get(doc.id)` — the hash is only ever compared **against the same document id**. `content_hash` is a column on the document row (`backend/onyx/db/models.py:1137`: `content_hash: Mapped[str | None]`), described as "MD5 hash of title + section text at last successful index. Used to skip re-indexing when content hasn't changed." It is a **staleness gate, not a content-addressed cache**. It can answer "has this row changed?" It cannot answer "have I ever seen these bytes before?"

Consequences for the rename test:

- **Identity-preserving connector where the title is set** (e.g. `file`, which sets `title=`): `content_hash()` includes the title —
  `backend/onyx/connectors/models.py:325-327`:
  ```python
  raw = f"{self.title or ''}||{' '.join(parts)}||{meta}||{owners}"
  return hashlib.md5(raw.encode(), usedforsecurity=False).hexdigest()
  ```
  A rename changes the title → the hash changes → gate 2 fails → **the document is fully re-chunked, re-embedded and re-written to the vector store**. No extraction cache, no chunk reuse, no embedding reuse. Confirmed by the pipeline's own test: `backend/tests/unit/onyx/indexing/test_indexing_pipeline.py:940` `test_content_hash_changes_with_title`.

- **Identity-preserving connector where the title is NOT set** (Dropbox, SharePoint, Box — they set `semantic_identifier=entry.name` and leave `title=None`): here Onyx has the opposite bug. `content_hash()` documents itself as *"Excludes: semantic_identifier (deterministically derived from other fields)"* (`backend/onyx/connectors/models.py:307`) — but for a file connector `semantic_identifier` **is the filename**, and it is what actually gets indexed as the title:
  `backend/onyx/connectors/models.py:352-360`:
  ```python
  def get_title_for_document_index(self) -> str | None:
      ...
      title = self.semantic_identifier if self.title is None else self.title
  ```
  So a Dropbox rename does not move `client_modified`, gate 1 skips the doc outright, and the index keeps the **old filename** as both the displayed `semantic_id` and the embedded chunk title, indefinitely — until some unrelated content edit bumps the timestamp. Renames are not just expensive here; they are **silently lost**.

- **Path-identity connector (S3/Confluence)**: a rename is indistinguishable from *delete + create*. New id, cold-start pipeline: download, extract, chunk, embed, index. Old id survives as an orphan until pruning. **100% of derived work discarded.**

**Verdict A2: NO reuse of derived work in any case.** There is no code path anywhere in `backend/onyx/indexing/` that carries chunks or embeddings from one document id to another, and no path that reuses embeddings for an unchanged body under a changed title. The `port_reembed.py` / `run_targeted_reindex.py` machinery exists to *re-embed* on model change, not to avoid re-embedding.

### A3. THE MOVE TEST

Identical to A2 mechanically, with one addition: Onyx does model folder membership, via a hierarchy table.

`backend/onyx/db/models.py:1010-1094` — `HierarchyNode(raw_node_id, display_name, source, node_type, parent_id, document_id)`, uniquely keyed:
```python
UniqueConstraint("raw_node_id", "source", name="uq_hierarchy_node_raw_id_source")
```
and documents point at their container by FK: `backend/onyx/db/models.py:1174-1177`
```python
parent_hierarchy_node_id: Mapped[int | None] = mapped_column(
    ForeignKey("hierarchy_node.id", ondelete="SET NULL"), nullable=True, index=True)
```

So a **move** on a provider-id connector (SharePoint, Box, Dropbox) is representable as a single FK repoint. But:

1. Onyx only learns the new parent when the connector re-emits the document (`parent_hierarchy_raw_node_id` on `DocumentBase`, `backend/onyx/connectors/models.py:240`), which means the document went through the pipeline again anyway.
2. For **Dropbox specifically the move is invisible**: a move does not change `client_modified`, and the Dropbox connector filters purely on it (`backend/onyx/connectors/dropbox/connector.py:88-93`). Dropbox also never sets `parent_hierarchy_raw_node_id` on its documents at all — see `:105-113`, where only `metadata={"type": "article"}` is set. **Dropbox documents have no folder membership in Onyx.**
3. For blob storage, the "move" is a new key → a new document, as in A2.

There is **no move event, no location-change record, and no path column**. The current parent is overwritten in place; the previous location is not retained (see C1).

**Verdict A3: PARTIAL for provider-id connectors (the FK can be repointed, but only as a side effect of a full re-index), NO for path-id connectors, and NOT AT ALL for Dropbox.**

### A4. THE FOLDER-RENAME TEST (folder with 1000 files)

This is the one Onyx handles reasonably. Folder rename is an in-place `UPDATE` of one row:

`backend/onyx/db/hierarchy.py:320-333`
```python
existing_node = get_hierarchy_node_by_raw_id(db_session, node.raw_node_id, source)
if existing_node:
    # Update existing node
    existing_node.display_name = node.display_name
    existing_node.link = node.link
    existing_node.node_type = node.node_type
    existing_node.parent_id = parent_id
```

Because the node is keyed on the **provider's** `raw_node_id`, not its name, renaming a folder updates `display_name` and touches **zero descendants**. Descendant documents keep their `parent_hierarchy_node_id` FK. No re-index of the 1000 files is triggered *by the hierarchy layer*.

Two caveats:
- This only holds where the connector supplies a stable `raw_node_id`. Confluence deliberately uses the **URL** as the node id to match its document ids — `backend/onyx/connectors/confluence/connector.py:397-413`: `raw_node_id=page_url,  # Use URL to match document.id`. So a Confluence page/space rename creates a *new* hierarchy node and orphans the old one (`parent_id` is `ondelete="SET NULL"`, commented "*orphan children for cleanup via pruning*", `backend/onyx/db/models.py:1157-1160`).
- The 1000 descendant documents will still be re-crawled and re-hashed on the next full sweep by connectors that do a full crawl (Dropbox: always; see B1); the hierarchy layer just doesn't *cause* it.

**Verdict A4: YES for provider-id connectors — this is genuinely done well.** It is also the only part of the identity problem Onyx has explicitly modelled.

### A5. THE DELETE → RESTORE TEST

**Deletes are hard deletes. There are no tombstones.**

`backend/onyx/db/document.py:1236-1276`
```python
def delete_documents_complete__no_commit(db_session: Session, document_ids: list[str]) -> None:
    """This completely deletes the documents from the db, including all foreign key relationships"""
    delete_from_kg_relationships__no_commit(...)
    delete_from_kg_entities__no_commit(...)
    ...
    delete_chunk_stats_by_connector_credential_pair__no_commit(...)
    delete_documents_by_connector_credential_pair__no_commit(db_session, document_ids)
    delete_document_feedback_for_documents__no_commit(...)
    delete_document_tags_for_documents__no_commit(...)
    delete_documents__no_commit(db_session, document_ids)
```

Every trace is destroyed: the row, the cc-pair link, chunk stats, tags, retrieval feedback, and the knowledge-graph entities/relationships extracted from it. `Document` has a `hidden: Mapped[bool]` column (`backend/onyx/db/models.py:1109`) but that is an admin "hide from search" control, not a deletion tombstone — the delete path does not use it.

**Restore behaviour:** re-adding the same file gets the same *id* on a provider-id connector only if the provider reissues the same id (Dropbox does not — a delete+re-upload gets a new `id:`; a Dropbox *restore from trash* does keep it). Because the row was hard-deleted, `content_hash` is gone, so gate 2 cannot fire and **the document is re-extracted, re-chunked and re-embedded from scratch even when the bytes are byte-identical to what was indexed yesterday.** All boost/feedback/tag history is gone permanently.

**Verdict A5: NO. Hard delete, no tombstone, no history, full recompute on restore.**

### A6. THE DUPLICATE TEST

**No cross-document deduplication exists.** Two document ids with byte-identical content are processed twice, chunked twice, embedded twice, and stored twice.

Evidence — the only hash comparison in the pipeline is same-id (`backend/onyx/indexing/indexing_pipeline.py:396-403`):
```python
db_doc = id_to_db_doc_map.get(doc.id)
if db_doc and db_doc.content_hash == content_hash:
```
There is no index on `document.content_hash` (`backend/onyx/db/models.py:1137` — plain nullable `String`, no `index=True`), so it cannot even be *queried* by hash efficiently. There is no `content` table, no blob-by-digest store keyed on the indexable content, and no chunk/embedding cache keyed on anything but `(document_id, chunk_id)`.

The one place Onyx does dedup by content is **within a single web-crawl session, on text only, in memory, discarded afterwards** — `backend/onyx/connectors/web/connector.py:104, 656-662`:
```python
self.content_hashes: set[int] = set()
...
if hashed_text in session_ctx.content_hashes:
    ...
session_ctx.content_hashes.add(hashed_text)
```
That is a crawler trap-avoidance measure, not a derived-work cache. Nothing persists.

**Two connectors over the same SharePoint site, or the same PDF at two S3 keys, means paying the extraction + embedding bill twice and storing two copies.** In fact `DocumentByConnectorCredentialPair` (`backend/onyx/db/models.py:3099`) exists precisely to let *one* document id be claimed by *multiple* cc-pairs — but it only merges when the connectors happen to mint the identical id string, i.e. when they are the same connector type against the same provider. Cross-source identical content is never merged.

**Verdict A6: NO. Duplicated work and duplicated storage, by construction.**

---

## B. SYNC

### B1. Full crawl or incremental delta, per connector?

Onyx has four connector shapes (`backend/onyx/connectors/interfaces.py`): `LoadConnector.load_from_state()` (full state), `PollConnector.poll_source(start, end)` (time window), `CheckpointedConnector.load_from_checkpoint()` (resumable), and `SlimConnector.retrieve_all_slim_docs()` (ids only, for pruning). Every incremental mode is **timestamp-window based**, not event/cursor based.

**Only 17 of ~50 connectors are checkpointed** (`grep -rl CheckpointedConnector backend/onyx/connectors/`): bitbucket, box, braintrust, canvas, confluence, drupal_wiki, github, gmail, gong, google_drive, imap, jira, lumapps, sharepoint, slack, teams, zendesk.

**Dropbox — full crawl, every time, no exceptions.**
`backend/onyx/connectors/dropbox/connector.py:34`
```python
class DropboxConnector(LoadConnector, PollConnector):
```
It is neither `CheckpointedConnector` nor `SlimConnector`. `load_from_state()` is literally `return self.poll_source(None, None)` (`:129-130`). `poll_source` walks the whole tree with `recursive=False` and manual recursion (`:78-121`), and the "incremental" filter is a client-side timestamp comparison **after** listing:
```python
modified_time = datetime_to_utc(entry.client_modified)
time_as_seconds = int(modified_time.timestamp())
if start and time_as_seconds < start:
    continue
```
The Dropbox API's actual delta mechanism (`files_list_folder_longpoll` / the recursive cursor from `/files/list_folder/continue`) is used only as an intra-folder pagination token (`:127` `files_list_folder_continue(result.cursor)`) and is **thrown away at the end of the run**. Every poll re-enumerates the entire account. Files that pass the timestamp filter are then **downloaded and text-extracted before any dedup gate runs** (`:95` `self._download_file(...)`, `:99` `extract_file_text(...)`), and `_get_shared_link` makes an extra 1–2 API calls per file (`:50-66`). The Dropbox connector is 181 lines and has no rename, move, delete, or hierarchy handling of any kind.

**SharePoint / OneDrive — real delta API, but with a hand-rolled timestamp token.** `backend/onyx/connectors/sharepoint/connector.py:2139-2169`:
```python
use_timestamp_token = start is not None and start > _EPOCH
initial_url = f"{self.graph_api_base}/drives/{drive_id}/root/delta"
if use_timestamp_token:
    token = quote(start.isoformat(timespec="seconds"))
    initial_url += f"?token={token}"
```
This is the crux: Onyx does **not** persist Microsoft Graph's opaque `deltaLink` between runs. It synthesises a token from the poll-window start timestamp. That throws away everything Graph's real delta stream provides — including the `deleted` facet on removed items. `DRIVE_ITEM_DELETED_PROPERTY = "deleted"` is defined at `:171` but grep shows **no code that reads it**; the only other `deleted` hit in the 3,809-line file is a 404 comment at `:476`. Onyx sees Graph's change feed and discards the change semantics, keeping only "was it modified after T".

The failure mode is a filed, open bug — **#13583** (2026-07-29), *"When files are copied, moved, or synced into a OneDrive or SharePoint folder"* Graph keeps the old `lastModifiedDateTime`, Onyx's timestamp filter skips them, and they *"only become indexed after performing a manual full re-index."* https://github.com/onyx-dot-app/onyx/issues/13583

**S3/GCS/Azure Blob** (`backend/onyx/connectors/blob/connector.py`) — full bucket listing, timestamp filter, no checkpoint, no delta.

### B2. Is a cursor/checkpoint persisted? Where, and what is in it?

Yes, but it is a **crash-resume checkpoint for a single index attempt, not a durable sync cursor.**

Storage: the file store (S3/MinIO/Postgres blob), one JSON blob per index attempt, pointer on the `index_attempt` row.
`backend/onyx/background/indexing/checkpointing_utils.py:29-51`
```python
def save_checkpoint(db_session, index_attempt_id, checkpoint) -> str:
    checkpoint_pointer = _build_checkpoint_pointer(index_attempt_id)
    file_store = get_default_file_store()
    file_store.save_file(
        content=BytesIO(checkpoint.model_dump_json().encode()),
        file_origin=FileOrigin.INDEXING_CHECKPOINT, ...)
```

The decisive detail is the reuse condition — `backend/onyx/background/indexing/checkpointing_utils.py:105-113`:
```python
checkpoint_candidates = [
    candidate for candidate in checkpoint_candidates
    if (candidate.poll_range_start == window_start
        and candidate.poll_range_end == window_end
        and candidate.status.should_reuse_checkpoint()
        and candidate.checkpoint_pointer is not None)
]
```
A checkpoint is only reused when the **poll window is byte-identical**. A new scheduled sync has a new window, so it always calls `connector.build_dummy_checkpoint()` and starts from scratch. There is no long-lived per-cc-pair cursor row anywhere in the schema. And after `_NUM_RECENT_ATTEMPTS_TO_CONSIDER` failures with no progress, even the resume checkpoint is discarded (`:86-101`).

Contents, for the most sophisticated example — `backend/onyx/connectors/sharepoint/connector.py:487-514`:
```python
class SharepointConnectorCheckpoint(ConnectorCheckpoint):
    cached_site_descriptors: deque[SiteDescriptor] | None = None
    current_site_descriptor: SiteDescriptor | None = None
    cached_drive_names: deque[str] | None = None
    current_drive_name: str | None = None
    current_drive_web_url: str | None = None
    current_drive_id: str | None = None
    current_drive_delta_next_link: str | None = None
    process_site_pages: bool = False
    seen_hierarchy_node_raw_ids: set[str] = Field(default_factory=set)
    seen_document_ids: set[str] = Field(default_factory=set)
```
This is a **traversal position** (which site, which drive, which page of the delta response), plus an in-memory dedup set that grows with every document seen. The base class has one field — `has_more: bool` (`backend/onyx/connectors/models.py:511-512`) — with a live TODO: *"maybe move this to something disk-based to handle extremely large checkpoints?"*

### B3. Webhooks/push, or polling only?

**Polling only.** `EventConnector` is declared at `backend/onyx/connectors/interfaces.py:264` and `factory.py:85-92` will reject `InputType.EVENT` for non-implementors — but **no connector in the tree implements it.** `grep -rl EventConnector backend/onyx/connectors/` returns only `interfaces.py`, `factory.py`, and `README.md`. The README is explicit (`backend/onyx/connectors/README.md`, "Event Based connectors"):

> "Currently not used by the background job, this exists for future design purposes."

and again under Connector Implementation: *"There is not yet a process to listen for EventConnector events, this will come down the line."*

There are no webhook receiver endpoints under `backend/onyx/server/` (`grep -rl webhook backend/onyx/server/` → nothing). The EE hook system (`backend/onyx/hooks/`) is webhooks **outbound from** Onyx, not inbound change notification.

### B4. Is there a reconciliation scan to recover missed events?

**Yes — and it is the only safety net, but it is a full-corpus set difference and its default period is 7 days.**

`backend/onyx/background/celery/tasks/pruning/tasks.py:680-692`
```python
all_indexed_document_ids = {
    doc.id for doc in get_documents_for_connector_credential_pair(
        db_session=db_session, connector_id=connector_id, credential_id=credential_id)
}
# generate list of docs to remove (no longer in the source)
doc_ids_to_remove = list(all_indexed_document_ids - all_connector_doc_ids.keys())
```
Default cadence: `DEFAULT_PRUNING_FREQ = 60 * 60 * 24 * 7  # 7 days` (`backend/onyx/configs/app_configs.py:1420`).

Enumeration falls back badly for non-slim connectors — `backend/onyx/background/celery/celery_utils.py:181-199`:
```python
if isinstance(runnable_connector, SlimConnector):
    raw_batch_generator = runnable_connector.retrieve_all_slim_docs()
...
elif isinstance(runnable_connector, LoadConnector):
    raw_batch_generator = runnable_connector.load_from_state()
elif isinstance(runnable_connector, PollConnector):
    start = datetime(1970, 1, 1, tzinfo=timezone.utc).timestamp()
    end = datetime.now(timezone.utc).timestamp()
    raw_batch_generator = runnable_connector.poll_source(start=start, end=end)
```
Dropbox is `LoadConnector, PollConnector` and not slim. So **the weekly Dropbox prune downloads and text-extracts every file in the entire Dropbox account, just to learn the list of ids.** The comment at `:164-166` acknowledges the shape of the problem ("Pruning only needs doc ids, but non-slim... connectors won't yield a doc without staging its CSV") without fixing it.

The reconciliation being a raw set difference with no sanity guard has already caused a mass data loss in production — **#1161** (2024-03-02), *"Web connector - documents deleted when no internet connection"*, verbatim log: *"(also removed 976 docs that were detected as deleted in the source)"*. https://github.com/onyx-dot-app/onyx/issues/1161

Note also that Postgres↔vector-store reconciliation does **not** exist as a task — **#3504** (closed stale), *"I have some orphans' references in the PostgreSQL DB"*, asking for exactly that. https://github.com/onyx-dot-app/onyx/issues/3504

### B5. How are deletions detected?

**Only by the pruning set difference in B4.** No connector consumes a provider deletion event; the SharePoint `deleted` facet constant is defined and unused (B1). This has been the #1 recurring class of bug report in the tracker for three years:

- **#938** "Automatically remove documents that are not present in the source any more" (closed 2024-01-12) — *"I don't see such a mechanism yet"*. This is the origin of the pruning job.
- **#1028** "SharePoint connector - Deleted documents kept on index" (closed 2024-02-01) — *"I delete 8 documents from the SharePoint site and re-run the index → The removed documents are still in index"*.
- **#1222** "Deleted pages in confluence still indexed (even after full re-index)" (closed 2024-03-17) — *"still available after triggering a manual re-index – full index"*; a commenter: *"I still see entries in Postgres."*
- **#5013** "S3 Connector Does Not Remove Deleted Files from Index (Pruning/Sync Missing)" — **closed by the stale bot, never fixed**, 2025-07-11 — *"files that are deleted from the S3 bucket remain indexed and are still being served"*; *"No pruning logic wired to remove orphaned entries."* A second user: *"Same for google drive connector also..."* https://github.com/onyx-dot-app/onyx/issues/5013

---

## C. HISTORY

### C1. Location history — **NO.**
`Document` has exactly one location field, `parent_hierarchy_node_id` (`backend/onyx/db/models.py:1174-1177`), and it is overwritten in place. There is no `document_location_history` table, no `previous_path` column, no `moved_at`. The hierarchy tree itself is also overwritten in place (`backend/onyx/db/hierarchy.py:322-328`). There is not even a stored path or key for a document — the S3 connector's object key exists only as a substring of the primary key. Asking "where did this file used to live" is unanswerable.

### C2. Content version history — **NO.**
`Document` stores one `content_hash` (`:1137`), one `doc_updated_at`, one `chunk_count`. Chunks are overwritten. `grep` finds no `document_version`, `revision`, or `history` table in `backend/onyx/db/models.py`. The KG layer has `*_extraction_staging` tables, but those are workflow scratch space, deleted on document delete. Connectors that *could* supply revisions do not: the Confluence connector reads `page["version"]["when"]` and `page["version"]["by"]` (`backend/onyx/connectors/confluence/connector.py:581-600`) purely to fill `doc_updated_at` and `primary_owners` — the version number is discarded.

### C3. Tombstones or hard deletes — **HARD DELETES.**
`backend/onyx/db/document.py:1236-1276` `delete_documents_complete__no_commit` destroys the row and every dependent record: KG relationships, KG entities, both KG staging tables, chunk stats, the cc-pair link, retrieval feedback, and tags. See A5 for the listing. The `hidden` boolean (`backend/onyx/db/models.py:1109`) is an admin visibility toggle, unused by the delete path. There is no `deleted_at`, no soft-delete filter in any query, and no way to distinguish "never seen" from "was here and is gone."

This is not a theoretical gap — it produces resurrection bugs the maintainers had to patch around: **PR #12733** *"feat(reindex): sweep docs a port copy resurrects after a delete"*.

---

## D. ARCHITECTURE

### D1. Is derived work cached by content hash, or tied to a document row?

**Tied to the document row.** `document.content_hash` is a nullable, **unindexed** `String` column on `document` (`backend/onyx/db/models.py:1137`), compared only against the same `doc.id` (`backend/onyx/indexing/indexing_pipeline.py:400-403`). It is a change detector, not a cache key.

Concretely, nothing derived is content-addressed:
- **Extraction**: performed inline in the connector, before any gate. Dropbox calls `extract_file_text` on every file every poll (`backend/onyx/connectors/dropbox/connector.py:99`).
- **Chunks / embeddings**: written per `(document_id, chunk_index)`. The OpenSearch backend now derives chunk ids from `document_id` + `chunk_index` — and since the Vespa→OpenSearch migration uses a non-idempotent `client.create`, an id collision is a **hard failure**, not an overwrite (issue **#12420**, open, 2026-06-25: a Confluence attachment linked from several pages *"fails the whole index attempt"*).
- **Summaries / contextual RAG**: `doc_summary` and `chunk_context` are LLM outputs stored on the chunk and regenerated on re-index. Users have asked for exactly the decoupling we care about — **#13931** *"Allow changing the Contextual Retrieval LLM for future indexing without forcing a full reindex"*.

The `file_id` field on `DocumentBase`/`Document` (`backend/onyx/connectors/models.py:249`, `backend/onyx/db/models.py:1113`) points at a raw-bytes blob in the file store, but that store is keyed by connector-composed names (e.g. `backend/onyx/connectors/blob/connector.py:457`: `file_id=f"{self.bucket_type}_{self.bucket_name}_{key.replace('/', '_')}"` — **the path again**), not by digest.

### D2. Is enrichment pluggable? What is the extension interface?

**Barely, and it is Enterprise-licensed.** The extension surface is `backend/onyx/hooks/` — outbound HTTP webhooks at three fixed points (`backend/onyx/db/enums.py:589-592`):
```python
class HookPoint(str, PyEnum):
    DOCUMENT_INGESTION = "document_ingestion"
    DOCUMENT_PUSH = "document_push"
    QUERY_PROCESSING = "query_processing"
```
The design is explicitly closed to third parties — `backend/onyx/hooks/points/base.py`:
> "Each hook point is a concrete subclass of this class. Onyx engineers own these definitions — customers never touch this code."

The CE implementation is a no-op; the real HTTP call lives in `ee.onyx.hooks.executor` (`backend/onyx/hooks/executor.py:1-11`), and hooks are gated to single-tenant deployments (`backend/onyx/hooks/api_dependencies.py`).

Everything else in the enrichment chain — chunking, image summarisation, contextual RAG, content classification, the embedder — is in-tree code with no registry: `backend/onyx/indexing/{chunker,embedder,content_classification}.py`, `backend/onyx/document_index/chunk_content_enrichment.py`. Adding a stage means forking. There is no plugin entry-point mechanism anywhere in `backend/pyproject.toml`.

### D3. How much code is a new connector? Is the interface documented and stable?

Documented: yes, `backend/onyx/connectors/README.md` (127 lines) plus `backend/onyx/connectors/interfaces.py`. It is a decent doc that names the four flows and points at two reference PRs (#139, #3303).

Stable: no. The README's own reference PRs are from 2023–2024, `interfaces.py` now carries five overlapping ABCs (`LoadConnector`, `PollConnector`, `CheckpointedConnector`, `CheckpointedConnectorWithPermSync`, `SlimConnector`, `SlimConnectorWithPermSync`) plus `NormalizationResult`, `set_raw_file_callback`, and `normalize_url` bolted onto `BaseConnector`, and the `HierarchyNode` yield type was added to `GenerateDocumentsOutput` recently enough that most connectors still don't emit it.

Actual line counts (`backend/onyx/connectors/<name>/*.py`):

| dropbox | egnyte | blob | box | slack | confluence | sharepoint | google_drive |
|---|---|---|---|---|---|---|---|
| 181 | 373 | 730 | 1054 | 3727 | 3668 | 3809 | 4711 |

So: ~200 lines for a toy connector that does a full crawl and supports no deletion detection; **3,500–4,700 lines** for one that does checkpointing, permission sync, hierarchy, slim retrieval, and delta. The 20× spread between the naive and the correct implementation is itself the finding — the framework does not supply identity, delta, or reconciliation, so each connector reimplements them, badly and differently. The issue tracker bears this out: **#10059** (Gong) *"poll_range_start stuck at 1970-01-01"*, **#11805** / **#11913** (BookStack) exclusive-`lte` date filters dropping same-day updates, **#14012** (Slack, open) *"any reply arriving more than ~30 minutes after its thread was last indexed is permanently missed"*, **#14064** (open) *"Indexing silently stops forever for connectors with refresh_freq >= 1 hour."* Per-connector watermark arithmetic is wrong in both directions across the fleet.

### D4. Is the vector store / retrieval swappable?

**Yes — this is genuinely well factored.** `backend/onyx/document_index/interfaces_new.py` defines capability mixins — `SchemaVerifiable`, `Indexable`, `Deletable`, `Updatable`, `IdRetrievalCapable`, `HybridCapable`, `RandomCapable` — composed into `DocumentIndex` (`:478`). Two live backends behind a factory (`backend/onyx/document_index/factory.py`): `VespaDocumentIndex` and `OpenSearchDocumentIndex`, plus `DisabledDocumentIndex` (`disabled.py`) for vector-free operation via `DISABLE_VECTOR_DB`. The factory also models primary/secondary index pairs for zero-downtime embedding-model swaps (`_build_opensearch_pair`, `:48-70`), and there is a dedicated migration module (`onyx/db/opensearch_migration.py`) — evidence the abstraction has survived a real backend change in production.

Embeddings are likewise pluggable via a separate model server (`backend/onyx/natural_language_processing/`, `SearchSettings` in the DB).

---

## E. PRACTICALITIES

### E1. License, self-hostability, maintenance health

- **License: dual, not plain MIT.** Root `LICENSE` is MIT/Expat, but `backend/ee/`, `web/src/app/ee/`, and `web/src/ee/` are under the **Onyx Enterprise License** (`backend/ee/LICENSE`): *"may only be used in production, if you ... have agreed to, and are in compliance with, the Onyx Subscription Terms of Service ... and otherwise have a valid Onyx Enterprise License for the correct number of user seats."* It also asserts that DanswerAI retains title to **your** modifications and patches to `ee/` code. GitHub classifies the repo as `other`.
  This matters for us specifically: **permission sync, hooks, and much of the hierarchy ACL work live under `ee/`**, and the code is riddled with `fetch_ee_implementation_or_noop` (e.g. `backend/onyx/connectors/interfaces.py:82-88`) — the MIT core is deliberately hollowed out at the enterprise seams.
- **Self-hostable: yes**, unambiguously — `deployment/` has Docker Compose, Helm (`helm/onyx-0.8.19`), Kubernetes, and Terraform (`terraform-provider-onyx/`).
- **Maintenance health: excellent.** 31.7k stars, 4,370 forks. Latest release **v4.6.0, 2026-08-20** (roughly weekly cadence; `v4.5.6` on 2026-08-11). **1,745 commits in the last 3 months** (2026-06: 613, 2026-07: 641, 2026-08 partial: 317) ≈ 19/day. 222 all-time commit authors, 31 active in the last 3 months. Issues: **113 open / 1,214 closed.**
- **Caveat on that issue count**: the low open count is partly a stale bot. **#5013, #4567, #3504, #6457, #3779, #6493 were all closed at 90 days by the bot, not by a fix.** #10495 exists only because #4567 was auto-closed, and is itself now stale-labelled. Closed ≠ fixed here.

### E2. Provider coverage, especially Dropbox and SharePoint

~50 connector packages in `backend/onyx/connectors/`. Maturity is wildly uneven, and the LOC table in D3 is a fair proxy.

**Dropbox: effectively abandoned/unexercised.** 181 lines total. `LoadConnector, PollConnector` only — no checkpoint, no slim retrieval, no hierarchy nodes, no permission sync, full crawl with per-file download + extract + 1–2 extra sharing API calls. Tracker corroborates near-zero usage: only three substantive issues ever, all closed stale, none a reliability report — **#6457** *"the dropbox connector can only see the user's private files in a Team Dropbox setup"* (missing `Dropbox-API-Path-Root`, auto-closed unfixed), **#3779** *"Is there a way to specify a regex filter or select a particular folder"*, **#181** Dropbox Paper. The absence of rename/delete complaints for Dropbox is a sign nobody runs it at scale, not that it works.

**SharePoint: the most-developed connector and the most-reported broken one.** 3,809 lines with delta API, checkpointing, permission sync, hierarchy, and site-pages support — and **32 issues**, the highest of any connector. Sample: **#13583** (open) copied/moved files skipped due to `lastModifiedDateTime` filtering + *"invalid Graph Delta token"*; **#7860** OOM on large sites with no incremental sync; **#12554** unhandled `JSONDecodeError` *"intermittently fails the entire run"* on libraries >2K files; **#2831** *"the indexing process becomes frozen with no updates, and the re-indexing does not resolve"*; **#1697** `sites.get()` capped at 200 sites, *"I keep seeing 0 documents indexed"*; **#4114** *"no document is found through indexing"* when no site is specified; **#13255** OneDrive for Business unsupported; **#9422** delegated access (open); **#1028** deleted documents kept on index.

Everything else: Google Drive (4,711 lines) and Slack (3,727) are the other two first-class connectors. Confluence (3,668) is mature but has the worst identity model in the tree (URL-as-primary-key, A1/A4). S3/GCS/Azure Blob (730 lines) is path-keyed and, per **#5013**, has no working deletion path at all.

### E3. Scale evidence

**Not documented.** No published deployment size, document count, or benchmark exists in the repo. What the source implies:
- Multi-tenant is a first-class mode (`MULTI_TENANT`, `shared_configs.contextvars`, per-tenant index names), so the hosted product runs many tenants — but no per-tenant scale figure is given.
- `loadtest/` and `profiling/` directories exist; the `ConnectorCheckpoint` TODO (*"handle extremely large checkpoints"*, `backend/onyx/connectors/models.py:511`) and `seen_document_ids: set[str]` in the SharePoint checkpoint (which is serialised to JSON per page of delta results) point at unresolved scale friction in the sync layer specifically.
- **#7860** (SharePoint OOM on large sites) is the only concrete scale data point in the tracker, and it is a failure.

### E4. Issue tracker: rename / moved / duplicate / reindex / orphan / deleted / full sync

Searched issues (open + closed) and all 39 discussions.

**"rename" / "renamed" / "moved": no direct complaint exists.** Every `rename` hit is about model, persona, or tool names, or the danswer→onyx repo rename (**#3376**). This is a **genuine gap in the adversarial evidence** and must be stated as such: nobody has filed "Onyx re-indexed 10,000 files because I renamed a folder." The nearest thing is **#13583**, which reports the opposite failure (moves *silently skipped*) — consistent with our A2/A3 reading that moves and renames are invisible to the timestamp filter rather than expensive.

**Re-embedding whole corpora on every refresh — the strongest complaint cluster:**
- **#4567** "Web Connector reindexes all documents on each refresh instead of incremental indexing" (closed by stale bot, 2026-04-21) — *"reindexes all pages on each refresh attempt instead of only processing new or changed documents"*; *"significantly increases embedding token consumption."*
- **#10495** (open, 2026-04-23) — *"re-fetches and re-embeds every URL on every refresh, even when nothing has changed"*, filed because #4567 *"was auto-closed as stale without a fix."* https://github.com/onyx-dot-app/onyx/issues/10495

**Duplicates:**
- **#12420** (open, 2026-06-25) "Indexing: a duplicate document within one batch fails the index attempt" — a Confluence attachment linked from several pages: *"the connector yields that attachment as a document once per referencing page"* → OpenSearch 409 → *"fails the whole index attempt."* Note the direction: with the Vespa→OpenSearch move, duplicate identity now **breaks** ingestion rather than silently double-indexing. https://github.com/onyx-dot-app/onyx/issues/12420
- No user report of the same content appearing twice in results — consistent with A6 (it happens, it just costs money quietly rather than erroring).

**Orphans / deleted (see B5 for full quotes):** #938, #1028, #1222, #5013, #3504, #174, #1161. **#5013** is the single most damning: *"files that are deleted from the S3 bucket remain indexed and are still being served"* / *"No pruning logic wired to remove orphaned entries"* — closed by the stale bot, unfixed.

**Full sync / reindex:** #6495 (open) *"Lack of Bulk Re-Indexing Functionality (UI or API)"*, *"a significant operational limitation for on-premise deployments"*; #14012 (open, Slack) *"any reply arriving more than ~30 minutes after its thread was last indexed is permanently missed"*; #14064 (open) *"Indexing silently stops forever for connectors with refresh_freq >= 1 hour"*; #10059 (Gong) *"poll_range_start stuck at 1970-01-01"*.

---

## F. VERDICT

### F1. Does Onyx solve durable file identity? **NO.**

Single strongest piece of evidence — `backend/onyx/connectors/blob/connector.py:465`:
```python
id=f"{self.bucket_type}:{self.bucket_name}:{key}",
```
The primary key of the `document` table (`backend/onyx/db/models.py:1103`) is, for every S3/GCS/Azure Blob object, **the object path**. Rename the key and you get a new document, a cold-start pipeline (download → extract → chunk → embed → index), and an orphan that survives until a 7-day prune — a prune that, per **#5013**, *"files that are deleted from the S3 bucket remain indexed and are still being served"*, does not actually work for that connector.

Runner-up evidence, because it shows the absence is architectural rather than one bad connector: `backend/onyx/indexing/indexing_pipeline.py:400-403` is the **only** place in the codebase that compares content hashes, and it compares `db_doc.content_hash` for `id_to_db_doc_map.get(doc.id)` — same id only. Onyx has a staleness gate. It has no content-addressed store, no identity layer, no tombstones, no location history, and no cross-document reuse of any derived artifact. `document.content_hash` isn't even indexed, so hash-based lookup is not expressible.

Score by test: **A1 partial-by-accident, A2 NO, A3 partial→NO, A4 YES, A5 NO, A6 NO, C1 NO, C2 NO, C3 hard deletes, D1 row-tied.**

### F2. Could we use it instead of building? As a component?

**Instead of building: no.** Adopting Onyx would mean inheriting the exact defect we exist to fix, in the load-bearing position: identity is a `TEXT PRIMARY KEY` that ~50 independent connector authors fill in by convention. Fixing that inside Onyx is not a patch, it is a schema-and-connector-fleet rewrite: introduce a surrogate identity table, add `(provider, provider_id) → identity` and `content_digest → derived_work` indexes, rewrite every connector's id derivation, migrate every existing `document.id` and every chunk id in Vespa/OpenSearch (whose chunk ids are derived from `document_id`), and add tombstones plus a soft-delete filter to every query. And the parts you'd most need to touch for permissions and hierarchy sit under the `ee/` Enterprise License, which claims title to your patches.

**As a component: yes, in one direction only — as a downstream sink, not as the system of record.**

The clean seam is `backend/onyx/server/onyx_api/ingestion.py` plus `DocumentBase` (`backend/onyx/connectors/models.py:196`). We own identity, extraction, dedup, tombstones, and history; we push into Onyx via the ingestion API with `id` set to **our** durable identity, and let Onyx be the chunker + vector store + retrieval + chat UI. Two things make this attractive: `DocumentBase.id` is a free-form string, so our identity survives contact with it (this is what `NormalizationResult.candidate_document_ids` at `interfaces.py:29-42` was invented to paper over — we wouldn't need it); and the `DocumentIndex` abstraction (D4) means we aren't locked to one vector store. Two caveats: the ingestion API is documented as *"the ID is inferred before use if not provided"* — never let it infer, or you get `"ingestion_api_" + semantic_identifier` (`models.py:409`); and re-pushing a document under a **changed** id will not delete the old one, so we would have to drive deletes explicitly rather than rely on Onyx's pruning.

Realistically, the reusable surface is retrieval + chat + the connector *auth/API-client* code, not the sync layer. And note the connector code is the part we'd be tempted to lift and the part that's least worth lifting: Dropbox is 181 lines of full-crawl-with-download; the correct ones are 4,000 lines of per-connector watermark arithmetic that the tracker shows is wrong in both directions (#10059, #11805, #13583, #14012, #14064).

### F3. The one thing Onyx genuinely does better than a from-scratch design

**Two, honestly, and we should copy both.**

1. **The hierarchy-node model (A4).** `HierarchyNode` keyed on `UniqueConstraint("raw_node_id", "source")` with `Document.parent_hierarchy_node_id` as an FK (`backend/onyx/db/models.py:1010-1094`, `:1174`) makes folder rename an O(1) `UPDATE display_name` that touches zero descendants (`backend/onyx/db/hierarchy.py:322-328`). Containers are identified by provider id, not by name or path, and identity is separated from display. This is precisely the right shape, and it is the one place Onyx applied the durable-identity principle deliberately. We should adopt it verbatim — and extend it where Onyx stopped, by keeping the previous parent (C1) and by declining to let a connector use a URL as `raw_node_id` the way Confluence does (`connectors/confluence/connector.py:410`).

2. **The `DocumentIndex` capability-mixin abstraction (D4).** `SchemaVerifiable`/`Indexable`/`Deletable`/`Updatable`/`IdRetrievalCapable`/`HybridCapable`/`RandomCapable` composed into one interface, with a factory, two live backends, a `Disabled` implementation, and primary/secondary pairs for zero-downtime embedding-model swaps (`backend/onyx/document_index/interfaces_new.py`, `factory.py`). It has already survived a real Vespa→OpenSearch migration in production, which is more validation than a greenfield abstraction gets.

Beyond architecture, the honest advantage is **breadth and momentum we cannot match**: ~50 connectors' worth of provider API/auth/pagination/rate-limit drudgery, 19 commits a day, weekly releases, and a full chat/search product on top. Those are the things worth buying; identity is the thing worth building.
