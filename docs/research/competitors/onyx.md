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
