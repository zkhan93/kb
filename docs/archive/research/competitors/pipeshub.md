# PipesHub — adversarial competitive assessment

**Repo:** https://github.com/pipeshub-ai/pipeshub-ai (org: https://github.com/pipeshub-ai)
**Site:** https://pipeshub.com/
**Method:** repo cloned and read at commit `be45536a00aec264e18cfcc117f562d1f8045ac5` (2026-08-21). All claims below cite files in that tree. Marketing pages were not used as evidence.

> Reading convention: file paths are repo-relative to the pipeshub-ai clone.

---

## 0. Orientation — what this thing actually is

Two backends plus a React frontend:

- `backend/python/app` — FastAPI. Connectors, parsing, indexing pipeline, agent/chat, retrieval.
- `backend/nodejs/apps/src` — Express/TS. Auth, org/user mgmt, knowledge-base CRUD, conversation storage, storage service, Kafka producers.
- `frontend/` — React.
- Kafka for `sync-events` / `record-events`; ArangoDB **or** Neo4j as graph store; Qdrant / OpenSearch / Redis as vector store; etcd for encrypted config; MongoDB for conversations; Redis cache.

The unit of content is a **`Record`** (`backend/python/app/models/entities.py:208`) with ~30 subclasses (`FileRecord`, `MailRecord`, `TicketRecord`, `SharePointPageRecord`, `PullRequestRecord`, …). This is not a thin RAG wrapper — `entities.py` alone is 3,179 lines and the graph provider `backend/python/app/services/graph_db/arango/arango_http_provider.py` is >18,000 lines.

**Important structural fact for our thesis:** PipesHub has *two* identity concepts, not one.

| Field | Location | Meaning |
|---|---|---|
| `Record.id` | `entities.py:210` | internal UUID4, the graph `_key`. Per (source object, connector instance). |
| `Record.external_record_id` | `entities.py:216` | provider's own id (Drive fileId, Graph itemId, Dropbox id) |
| `Record.external_revision_id` | `entities.py:217` | provider revision/etag/content-hash |
| `Record.md5_hash` → `md5Checksum` | `entities.py:228`, `:352` | MD5 of *normalised* content |
| **`Record.virtual_record_id`** | `entities.py:230` | **the content-identity key. All derived work hangs off this, not off `id`.** |

---

## A. IDENTITY

### A1. Is there a durable document id independent of path/filename? — YES, two layers, and they are genuinely well designed

**Layer 1 — `external_record_id`.** Every connector keys its records on the provider's stable object id, not on a path. The record is looked up on resync by `(connector_id, external_record_id)`: see `backend/python/app/connectors/core/base/data_store/data_store.py:196` `delete_record_by_external_id(connector_id, external_id)` and the upsert path in `data_source_entities_processor.py`. `FileRecord.path` exists (`entities.py:430`) but is a *payload attribute*, not a key.

So path is not identity. Rename/move of a file cannot by itself create a new `Record` row — the provider id is unchanged.

**Layer 2 — `virtual_record_id` (vrid).** This is the interesting one and it is the closest thing in the OSS landscape to our thesis. All expensive derived work is stored under the vrid, **not** under the record id:

- Vector payloads: `backend/python/app/modules/transformers/vectorstore.py:182` — every point carries `"virtualRecordId": virtual_record_id` plus `"orgId"`.
- Parsed blocks + summaries in blob storage: `backend/python/app/modules/transformers/blob_storage.py:723-766` — `store_virtual_record_mapping(virtual_record_id, document_id, file_size_bytes)`, and lookups go `get_document_id_by_virtual_record_id(virtual_record_id)`.
- Reconciliation metadata: `blob_storage.get_reconciliation_metadata(virtual_record_id, org_id)`.
- Record summary vector id is derived from it: `vectorstore.py:368` `f"{virtual_record_id}{RECORD_SUMMARY_BLOCK_ID_SUFFIX}"`.

Where the vrid comes from is the crux: `backend/python/app/events/events.py:409-518` (`_check_duplicate_by_md5`) and `:686-720`.

```python
# events.py ~:429
content_for_hash = self._normalize_content_for_dedup(content=content, record_type=..., mime_type=...)
md5_checksum = hashlib.md5(content_for_hash).hexdigest()
...
duplicate_records = await self.graph_provider.find_duplicate_records(
    record_key=_record_key(doc), md5_checksum=md5_checksum,
    record_type=record_type, size_in_bytes=size_in_bytes)
```

If a duplicate with `indexingStatus == COMPLETED` (or `EMPTY`) is found, the new record **adopts the duplicate's vrid and its derived artefacts** (`events.py:466-490`):

```python
duplicate_fields = {
    "isDirty": False,
    "summaryDocumentId": processed_duplicate.get("summaryDocumentId"),
    "virtualRecordId":  processed_duplicate.get("virtualRecordId"),
    "indexingStatus":   processed_duplicate.get("indexingStatus"),
    ...
}
await self.update_record_fields(doc, duplicate_fields)
await self.graph_provider.copy_document_relationships(...)
return True   # skip all parsing/embedding
```

Otherwise a fresh `uuid4()` is minted (`events.py:704-707`) and persisted *before* parsing begins, with an explicit comment about crash-retry so orphan vectors are re-targeted rather than abandoned.

**Verdict A1:** durable id exists (`external_record_id`), and a separate content-identity key exists (`virtual_record_id`). This is materially more than "a document row with a path".

**Caveat that matters:** the vrid is *not* the content hash. It is a UUID that a content hash is used to *route* to. So there is no way to ask "have I ever processed these bytes?" without first writing a `Record` row, streaming the bytes, hashing them, and querying `find_duplicate_records`. The dedup is a lookup-then-adopt at index time, not a content-addressed store.

### A2. THE RENAME TEST — **PASSES.** Identity preserved, derived work preserved, no re-index event.

I initially mis-read this by reasoning from the MD5 dedup path. That path is downstream of a gate that makes it moot. The gate is `external_revision_id`.

`backend/python/app/connectors/core/base/data_processor/data_source_entities_processor.py:974-1035` — the upsert path for an already-known record:

```python
record.id = existing_record.id                      # <- vertex reused, always
...
if existing_record.indexing_status == ProgressStatus.COMPLETED.value:
    if record.external_revision_id != existing_record.external_revision_id:
        # Real content change on an indexed record: reset so it re-queues
        record.indexing_status = ProgressStatus.NOT_STARTED.value
    else:
        # Unchanged content stays COMPLETED (blocks re-publish below).
        # Resetting unconditionally made every full re-sync re-embed the
        # entire already-indexed set, and clobbered AUTO_INDEX_OFF ...
        record.indexing_status = ProgressStatus.COMPLETED.value
...
if record.external_revision_id != existing_record.external_revision_id:
    await self._handle_updated_record(record, existing_record, tx_store)
```

Three things follow, all of them the behaviour we want:

1. **`record.id = existing_record.id`** — the internal UUID and therefore the vrid, all graph edges, permissions, and citations survive. Lookup is by `(connector_id, external_record_id)`.
2. **`_handle_updated_record` — which is what publishes the `updateRecord` Kafka event — is only called when the revision id changed.** A rename does not change a Drive `headRevisionId` or a SharePoint eTag, so **no record-event is published at all**. Nothing is re-downloaded, re-parsed, re-embedded, or re-summarised. The MD5 dedup logic in `events.py` is never reached.
3. `version` is bumped **only** on a real content change (`:988-992`), so the counter tracks content, not metadata churn.

The inline comments show this was a bug they hit and fixed deliberately: *"Resetting unconditionally made every full re-sync re-embed the entire already-indexed set"*, and on `weburl`: *"Overwriting unconditionally would (a) revert renames / moves where the connector re-saves the new URL on every sync"* (`:993-1000`).

**And for connectors where the provider id IS path-derived** (git: GitHub, GitLab — the blob's identity is its path) there is a dedicated, explicitly-documented move API. `data_source_entities_processor.py:1255-1272`:

```python
async def on_records_moved(self, moves: list[tuple[str, Record, list[Permission]]]) -> None:
    """Apply in-place rename / move for a batch of records.
    ...
    For each move the existing DB vertex is reused (same ``id``), avoiding a
    delete-and-recreate cycle.  The parent-child edge is re-pointed to the new
    parent.  A ``updateRecord`` Kafka event (triggering re-indexing) is emitted
    **only** when the blob SHA changed; a pure rename without content change
    produces no re-index event, which avoids redundant embedding work.
    """
```

Body (`:1289-1345`): resolves the old vertex by the *old* external id, `new_record.id = old_record.id`, drops and re-points the stale `PARENT_CHILD` edge, carries forward `source_created_at`/`source_updated_at`, preserves `indexing_status == COMPLETED` when `content_changed` is false, and appends to `records_to_reindex` **only** if `content_changed`.

Callers: `sources/github_teams/repos.py:541`, `sources/gitlab/repos.py:545`, and `sources/localKB/handlers/kb_service.py:2510` (user drag-and-drop in the KB UI).

There is also an explicit metadata-only update entry point: `on_record_metadata_update` (`data_source_entities_processor.py:1242-1255`) calls `_process_record` and then `_preserve_indexing_state` (`:1213-1240`) — **so a rename does not re-embed, by design and by name.**

How each connector detects the rename varies in quality:
- **Google Drive individual** (`sources/google/drive/individual/connector.py:426-442`) compares name, revision, `drive_id`, *and* `parent_external_record_id` → `metadata_changed`. Best.
- **OneDrive** (`sources/microsoft/onedrive/connector.py:328-333`) compares `e_tag` / `record_name` / `last_modified` only — **no parent comparison**, so a pure move isn't flagged as a metadata change.
- **Dropbox team** (`sources/dropbox/connector.py:420-427`) compares only `record_name` and `rev` — a pure move (same name, same rev) sets `is_updated=False` and goes down the `on_new_records` path, which still re-points the edge and rewrites `path` in `_process_record`, so it converges anyway.

**A2 verdict: PASS.** This is exactly the property our thesis says is unsolved, and PipesHub has solved it — both for id-stable providers (revision gate) and for path-keyed providers (explicit move API). It is not a lucky side effect; the docstrings name the goal.

### A3. THE MOVE TEST — **PASSES**, same two mechanisms

Parentage is stored as data + edges (`entities.py:220`, `:263-265`, `:353`, plus `RECORD_RELATIONS` `PARENT_CHILD` edges), never as part of the key.

- id-stable providers: a move arrives as a delta on the same object id with an unchanged revision id → parent fields/edges updated via `_handle_parent_record`, `indexing_status` stays `COMPLETED`, no re-index event.
- path-keyed providers: `on_records_moved` re-points the edge on the reused vertex.

Confirmed by live integration test **TC-FF-011 "in-scope parent change (seed → nested) updates parent"** — asserts the new `parent_external_record_id` on the *same* `external_record_id`.

One blemish: `FileRecord.path` / `local_fs_relative_path` (`entities.py:430-431`) are denormalised strings updated on the moved record itself. Fine for a file.

### A4. THE FOLDER-RENAME TEST — **mostly passes**, with one stale-data blemish and one real cliff

Descendant→ancestor linkage is by **id** (`parentNodeId`, `externalParentId`, edges), not by path prefix. So renaming a folder does **not** require touching 1000 rows to keep the tree correct. That is the right design and it is what makes the rest work.

What actually happens to the 1000 descendants:

- **id-stable providers (Drive, Dropbox, SharePoint/OneDrive).** The provider delta typically re-emits descendants after an ancestor move. Each descendant hits `_process_record`, matches on `(connector_id, external_record_id)`, revision id unchanged → `indexing_status` stays `COMPLETED`, no `updateRecord` event. Cost: ~1000 graph upserts inside a transaction. **No re-parsing, no re-embedding.** Acceptable.
- **git providers.** A directory rename produces 1000 blob-path changes → 1000 `on_records_moved` tuples with unchanged blob SHAs → 1000 vertex reuses, zero re-index events. Explicitly designed for.
- **Blemish:** nothing rewrites the denormalised `FileRecord.path` on *descendants* when an ancestor is renamed. I found no subtree path-update code (greps for descendant path rewriting return nothing). The tree stays correct; the cached `path` string on descendants goes stale.
- **The real cliff** is not rename, it is **scope**: see A5 and the addendum. A folder that leaves the connector's sync scope triggers `delete_records_recursive` (`backend/python/app/connectors/core/base/data_store/graph_data_store.py:272`) and the descendants are hard-deleted.

`Record.is_placeholder` (`entities.py:258`) — *"Stub parent created for a not-yet-synced or out-of-scope ancestor; reconciled when the real record syncs"* — plus TC-FF-010's "placeholder sweep" test shows they handle partially-visible hierarchies deliberately.

### A5. THE DELETE→RESTORE TEST — hard delete, no tombstone, derived work lost

This is unambiguous and it is the clearest gap.

`delete_records_and_relations` (`backend/python/app/services/graph_db/arango/arango_http_provider.py:7407`) takes a `hard_delete: bool = False` parameter — and **ignores it**. The AQL unconditionally removes:

```aql
LET removed_record = (FOR doc IN records FILTER doc._key == @node_key REMOVE doc IN records RETURN OLD)
LET removed_file   = (FOR doc IN files   FILTER doc._key == @node_key REMOVE doc IN files   RETURN OLD)
LET removed_mail   = (FOR doc IN mails   FILTER doc._key == @node_key REMOVE doc IN mails   RETURN OLD)
```

`hard_delete` only changes a log string (`:7498`): `f"... {'hard' if hard_delete else 'soft'} deleted: {result}"`. **The flag is cosmetic.** All edges in `RECORD_RELATIONS`, `BELONGS_TO`, `BELONGS_TO_DEPARTMENT/CATEGORY/LANGUAGE/TOPIC`, `IS_OF_TYPE` are removed first (`:7443-7462`).

An `isDeleted` boolean *does* exist in the Arango schema (`backend/python/app/schema/arango/documents.py:222`, `:827`, `:869`, `:891`) and `Record.to_arango_base_record()` writes `"isDeleted": False` plus `deletedByUserId` (`entities.py:355-357`), and chat helpers filter on it (`backend/python/app/utils/chat_helpers.py:1154`, `:1259`). There is also `isDeletedAtSource` (`documents.py:89`, `:126`, `:733`). So the *schema* supports tombstones; the delete *path* does not use them for connector records.

Consequence: delete → restore = the record comes back with a **new UUID `id`**, all graph edges gone, citations pointing at the old id broken. The only thing that could rescue the derived work is the MD5 dedup — but only if another record with the same bytes still exists and is `COMPLETED`. If the deleted record was the sole holder of that vrid, its vectors are purged and everything is recomputed from scratch.

**A5: NO tombstones for connector records. Restore is a full recompute.**

### A6. THE DUPLICATE TEST — YES, this is the one they solved

Identical bytes at two paths, or in two different sources, are processed **once**. Mechanism as quoted in A1: `_check_duplicate_by_md5` → `find_duplicate_records(md5_checksum, record_type, size_in_bytes)` → adopt `virtualRecordId` + `summaryDocumentId` + `indexingStatus`, `copy_document_relationships`, skip parse and embed entirely.

There is an explicit in-flight guard too (`events.py:494-507`): if a duplicate is `IN_PROGRESS`, the newcomer is set to `QUEUED` rather than racing it.

Content normalisation before hashing is real, not naive — `_normalize_content_for_dedup` (`events.py:~360-407`) strips HTML to text via BeautifulSoup and canonicalises JSON block structures with `sort_keys=True`, so cosmetic markup churn doesn't defeat the hash.

Three concrete weaknesses:

1. **MD5, and the match requires `recordType` and `sizeInBytes` to agree** (`arango_http_provider.py:18198-18208`). Cross-*type* duplicates (same text as a PDF in Drive and as a Confluence page) will not match, because `recordType` differs. So "identical content in two sources" only dedups when the two sources produce the same record type.
2. **No `orgId` filter in `find_duplicate_records`** — neither the Arango (`:18186-18212`) nor the Neo4j (`neo4j_provider.py:3775-3784`) query constrains by org. In a multi-tenant deployment, org B's record can adopt org A's vrid. Vector payloads carry `orgId` (`vectorstore.py:185`) and retrieval filters `must={"orgId": org_id, "virtualRecordId": ...}` (`retrieval_service.py:388`, `:392`), so this does not leak org A's content to org B — instead org B's record ends up marked `COMPLETED` with **zero retrievable vectors under its own org**. That is a silent correctness bug, not a security bug, but it's a real one.
3. The dedup only fires *after* the bytes have been downloaded and hashed in the indexing consumer. No pre-fetch hash check against provider-supplied checksums (Drive returns `md5Checksum`/`sha256Checksum` and the connector requests them — `backend/python/app/connectors/sources/google/common/drive_file_fields.py:12` — but that value is not used to skip the download).

---

## C. HISTORY

### C1. Location history — NOT PRESENT
No `previousName`, `nameHistory`, `pathHistory`, or move-event log anywhere in `backend/python/app` or `backend/nodejs/apps/src` (greps for all of these return nothing). Current parentage and current `path` only; prior locations are overwritten.

### C2. Content version history — PARTIAL, and not for connector records
- `Record.version: int` (`entities.py:222`) is a scalar counter written to `version`; there is no per-version content retained on the record.
- The **storage service** does keep a `versionHistory` array for uploaded documents: `backend/nodejs/apps/src/modules/storage/controllers/storage.controller.ts:412-418`, consumed by `blob_storage.get_document_version_history(org_id, document_id)` (`backend/python/app/modules/transformers/blob_storage.py:2147`) and `backend/python/app/services/artifact_registry/versioning.py:157`. This is for uploaded/KB documents and sandbox artifacts, not for connector-synced files.
- Reconciliation keeps only the *previous* block metadata for one vrid, for diffing — one generation, not a history.

### C3. Tombstones or hard deletes — **HARD DELETES, confirmed repo-wide**

The delete API surface, all physical:
- `connectors/core/base/data_processor/data_source_entities_processor.py:1448-1459` `on_record_deleted` → `delete_single_record`. Docstring: *"Removes the record vertex, every edge on it, and its isOfType type doc."*
- `:1461-1499` `on_records_deleted_cascade` → `delete_records_recursive`, *"each root id … together with its whole containment subtree"*.
- Providers: `services/graph_db/arango/arango_http_provider.py:11953+`, `:12095-12193`; `neo4j/neo4j_provider.py:9973+`, `:10105+`.
- `delete_records_and_relations` (`arango_http_provider.py:7407`) takes `hard_delete: bool = False` and **ignores it** — the AQL always `REMOVE`s, and the flag only selects the word "hard"/"soft" in a log line at `:7498`. **The parameter is cosmetic.**

`isDeleted` exists in the Arango schema (`schema/arango/documents.py:222`, plus `isDeletedAtSource` at `:89`, `:126`, `:733`), and the delete query even filters `FILTER rec != null AND rec.isDeleted != true` (`arango_http_provider.py:12120`) — but **no connector code ever sets either flag.** A repo-wide grep for `isDeleted` / `soft_delete` / `tombstone` returns only: Salesforce's *source-side* `IsDeleted` column (`sources/salesforce/connector.py:503`, `:5114`), GitHub/GitLab node filters, KB API response models, chat-time filters, and the literal `"isDeleted": False` written on create (`models/entities.py:354`). **There is no soft-delete path and no tombstone anywhere in the product.**

Vector cleanup is correctly ordered and refcount-aware: `_publish_delete_events` (`data_source_entities_processor.py:1427-1446`) emits `deleteRecord` on `record-events` **after** the DB transaction commits, with the comment *"so the graph vertex is gone before the indexing consumer runs its cleanup — a guard there skips vector deletion while a graph record still references the virtualRecordId."* Payloads skip records with no `virtualRecordId` (`arango_http_provider.py:12155-12165`), so never-indexed records produce no event. Good engineering — but it is cleanup, not preservation.

---

## D. ARCHITECTURE

### D1. Is derived work cached by content hash, or tied to a document row? — Keyed by `virtual_record_id`, which is *assigned* by content hash and **reference-counted**

Derived work is keyed by vrid; vrid is a UUID reached through an MD5 lookup. One indirection short of content-addressed — but with a refcount, which is the part I did not expect to find.

`backend/python/app/modules/indexing/run.py:58-175` (`bulk_delete_embeddings`) refuses to delete a vrid's vectors while any record still points at it:

```python
remaining_records = await self.graph_provider.get_records_by_virtual_record_id(virtual_record_id=virtual_record_id)
if remaining_records:
    skipped_virtual_record_ids.append(virtual_record_id)
    self.logger.info(f"⏭️ Skipping bulk deletion for virtual_record_id {virtual_record_id} "
                     f"because it is still referenced by records: {remaining_records}")
    continue
```

On exception it also skips, with the comment *"Skipping this ID to avoid accidental data loss."* It then deletes the `virtualRecordToDocIdMapping` entries and batches the Qdrant/OpenSearch point deletion.

So the vrid behaves as a **reference-counted shared derived-artefact handle**. Deduped twins genuinely share one embedding set, and deleting one twin does not blind the other. Practical scorecard:

- Two records with identical bytes share one set of blocks/vectors/summary. ✅
- Deleting one of N twins leaves the artefacts intact for the survivors. ✅ (refcounted)
- Deleting the **last** record holding a vrid destroys the derived work permanently — there is no content-keyed cache underneath to fall back on. ❌ This is the delete→restore gap (A5).
- No content-hash→artefact table exists. `store_virtual_record_mapping` maps vrid→storage document id; md5 lives only as an indexed record field (`neo4j_provider.py:380-383` creates the index and labels it *"duplicate detection"*).
- **Not refcount-safe everywhere:** the singular `VectorStore.delete_embeddings(virtual_record_id)` (`modules/transformers/vectorstore.py:701`) has **no** refcount check and is called from `pipeline.py:75` (first-pass reconciliation purge) and `pipeline.py:133`. If it ever runs on a shared vrid it wipes the twins' vectors. `events.py:686-701` mitigates by minting a fresh vrid when `len(records_with_vrid) > 1`, but only for reconciliation-enabled types.

### D2. Is enrichment pluggable? — Yes, a real interface, but not a plugin system
`backend/python/app/modules/transformers/transformer.py` is the whole contract:

```python
class Transformer(ABC):
    @abstractmethod
    async def apply(self, ctx: TransformContext) -> TransformContext: ...
```

with `TransformContext(record, settings, event_type, reconciliation_context, prev_virtual_record_id)`. Implementations: `DocumentExtraction`, `VectorStore`, `BlobStorage`, `GraphDB`, `BlockContainerValidator`, wired by `SinkOrchestrator` and `IndexingPipeline` (`pipeline.py`). Adding a stage means editing `pipeline.py`/`sink_orchestrator.py` — there is **no registry, entry-point discovery, or config-driven stage list**. It's a clean internal seam, not an extension point for third parties.

### D3. Cost of a new connector — documented, but heavy
`CONNECTOR_INTEGRATION_PLAYBOOK.md` in the repo root is a genuine, detailed playbook (architecture diagrams, graph model, checklist, Python backend steps, frontend integration, testing, pitfalls). Base classes live in `backend/python/app/connectors/core/{base,factory,interfaces,registry,sync}`. There is also a `backend/python/app/code-generator/` tree with API spec scaffolding per provider (clickhouse, monday, microsoft, salesforce, servicenow, zoom, azure_blob).

Actual sizes of existing connectors (Python only):

| Connector dir | LOC |
|---|---|
| `sources/microsoft` | 14,226 |
| `sources/google` | 13,199 |
| `sources/slack` | 8,827 |
| `sources/notion` | 6,606 |
| `sources/dropbox` | 3,168 |
| `sources/box` | 2,747 |

Plus frontend work per connector. So "a new connector" is a multi-thousand-line effort at the depth they build them. The interface is documented; whether it is *stable* is doubtful given 2,657 commits with no 1.0 release (see E1).

### D4. Vector store / retrieval swappable — YES, genuinely
`backend/python/app/services/vector_db/` contains `qdrant/`, `opensearch/`, `redis/`, an `interface/`, and two factories (`vector_db_factory.py`, `vector_db_provider_factory.py`). Graph store is likewise dual-implemented: `services/graph_db/{arango,neo4j}` behind `IGraphDBProvider` with `graph_db_provider_factory.py`. LLM/embedding providers are config-driven (`app/config/ai_models`, `get_llm_for_role`).

This is real pluggability, and it is the part of the architecture I'd rate highest. The cost is visible though: `arango_http_provider.py` is >18,000 lines and `neo4j_provider.py` must mirror every method — the abstraction is wide, so both implementations drift (the missing `orgId` filter in A6 is present in *both*, which is at least consistent).

### D5. Stack and deployment shape
- **Python/FastAPI** (connectors, indexing, retrieval, agents) + **Node/Express TS** (auth, org, KB, storage, conversations) + **React** frontend.
- **Kafka** — `sync-events` and `record-events` topics decouple connector→indexer.
- **ArangoDB or Neo4j** graph + **Qdrant/OpenSearch/Redis** vectors + **MongoDB** (conversations) + **Redis** + **etcd** (encrypted config).
- **Docling** as an external parsing service, plus in-process PDFPlumber+OpenCV and VLM OCR paths (`events/processor.py`).
- Deployment: `deployment/docker-compose/` (dev, prod-legacy, integration variants for both graph DBs, hot-reload) and `deployment/helm/pipeshub-ai` for Kubernetes. A sandbox Dockerfile for code execution.
- Also present: `backend/python/app/agent_loop_lib/` — a substantial in-house agent framework (tools, roles, hooks, control_plane, sandbox, eval). Notable: they are building an agent platform, not just search.

**Honest read on the stack:** this is a lot of moving parts for a self-hoster. Six stateful services minimum. That is a real adoption cost and a real operational surface.


---

## A (addendum) — the integration test suite settles the rename/move questions definitively

`integration-tests/connectors/google_drive_individual/google_drive_individual_integration_test.py` is a real, ordered, live-API test suite whose docstring (lines 3-19) is effectively the answer sheet for section A:

```
order 4  TC-FF-004  — file moved out of seed is deleted from graph
order 5  TC-FF-005  — file moved back into seed re-syncs
order 6  TC-FF-006  — folder moved out of seed cascade-deletes descendants
order 7  TC-FF-007  — folder moved back into seed pulls descendants
order 9  TC-FF-009  — rename in-scope file updates record name
order 10 TC-FF-010  — fixture root ancestor present via placeholder sweep
order 11 TC-FF-011  — in-scope parent change (seed → nested) updates parent
```

Reading the bodies:

- **In-scope rename (TC-FF-009, `:591-637`)** — asserts `record_name == new_name` for the **same** `external_record_id`, same `parent_external_record_id`. Identity preserved. ✅ Confirms A2.
- **In-scope move (TC-FF-011)** — asserts `parent_external_record_id` updated on the same `external_record_id`. Identity preserved. ✅ Confirms A3.
- **Move out of sync scope (TC-FF-004, `:351-393`)** — `_wait_record_absent(...)` with description *"deleted after scope exit"*. The record is **removed from the graph**, not tombstoned. Combined with A5's hard-delete finding, its vectors and blocks go too.
- **Move back into scope (TC-FF-005, `:396-433`)** — `_wait_record_present(...)` *"re-synced after scope enter"*. It comes back as a **fresh record with a new UUID**. Derived work is only salvaged if MD5 dedup finds a surviving twin.
- **Folder out of scope (TC-FF-006)** — *cascade-deletes descendants*, i.e. `delete_records_recursive`. A 1000-file folder moved out of scope destroys 1000 records and their derived work. Moved back → 1000 re-parses.

This is the crispest possible statement of the gap: **PipesHub treats "left my sync scope" as identical to "was deleted", and delete means gone.** Scope changes are the common case in real deployments (retuning `folder_ids`, changing a SharePoint site selection, narrowing a Drive shared-drive filter) — and indeed TC-FF-013/014/015 test exactly that: *"narrow folder_ids to nested drops seed-direct"* then *"widen folder_ids back to seed restores seed-direct"*. Narrow-then-widen a config = full recompute of everything that left and came back.

Credit where due: the fact that they wrote these fifteen ordered tests against live Google APIs means they *know* about this class of problem and have engineered deliberately. They just made the opposite choice from ours: cheap, correct, forgetful.

**Reconciliation-enabled types (the block-diff fast path) are a whitelist**, `backend/python/app/config/constants/arangodb.py:506-530`: SQL table/view, Google Docs/Sheets/Slides, PDF, DOCX, DOC, plain text, HTML, BLOCKS; extensions pdf, docx, doc, txt, md, mdx, html. **Not covered:** XLSX, PPTX (the binary Office ones), images, emails, Slack/Teams messages, tickets, code files. For those, any update re-embeds everything.

---

## B. SYNC

### B1. Full crawl or incremental delta, per connector?

Incremental delta is real and per-connector, using each provider's native mechanism. Not a re-crawl.

| Connector | Mechanism | Where |
|---|---|---|
| **Dropbox (team)** | `/files/list_folder/continue` cursor; first run `files_list_folder(path="", recursive=True)` | `connectors/sources/dropbox/connector.py:1210-1226` |
| **Dropbox (individual)** | same | `sources/dropbox_individual/connector.py:892-898` |
| **Dropbox team audit log** | `team_log_get_events_continue` for member/group/sharing events | `sources/dropbox/connector.py:1367-1468`, `:1498`, `:1739` |
| **OneDrive** | MS Graph `/users/{id}/drive/root/delta`, replays stored `deltaLink`/`nextLink` | `sources/microsoft/onedrive/connector.py:1155-1202` |
| **SharePoint Online** | Graph `/sites/{id}/drives/{id}/root/delta`; lists use `skipToken`; pages use a `lastSyncTime` watermark | `sources/microsoft/sharepoint_online/connector.py:1216-1304`, `:1801`, `:1956` |
| **Google Drive (individual)** | `changes.list` with `pageToken`, baseline from `changes_get_start_page_token()` | `sources/google/drive/individual/connector.py:1036-1310` |
| **Google Drive (team)** | per-user My Drive + per shared-drive `pageToken` | `sources/google/drive/team/connector.py:2224-2500` |

Caveat on SharePoint pages/lists: `lastSyncTime` is a **timestamp watermark, not a delta token** — that is a weaker guarantee (clock skew, items modified during a run).

### B2. Cursor/checkpoint persisted? — Yes, a proper abstraction

- Interface: `connectors/core/interfaces/sync_point/isync_point.py:5-20` (`ISyncPoint`).
- Implementation: `connectors/core/base/sync_point/sync_point.py`. Checkpoint scope enum at `:12-17` — `USERS`, `GROUPS`, `RECORDS`, `RECORD_GROUPS`.
- Key: `f"{org_id}/{connector_id}/{sync_data_point_type}/{record_type}/{entity_name}/{entity_id}"` (`:19-20`, `:29-30`). E.g. `"<orgId>/<connectorId>/records/DRIVE/users/<team_member_id>"`.
- Storage: ArangoDB collection **`syncPoints`** (`config/constants/arangodb.py:166`) / Neo4j label `SyncPoint` (`config/constants/neo4j.py:18`). Lookup by the `syncPointKey` *field*, not `_key` (`services/graph_db/arango/arango_http_provider.py:6357-6385`). Purged on connector delete (`:8136-8156`). **Nothing in etcd.**
- Contents: fixed `orgId`, `connectorId`, `syncPointKey`, `syncDataPointType` plus **arbitrary connector-supplied keys** — `cursor`, `deltaLink`, `nextLink`, `pageToken`, `skipToken`, `lastSyncTime` (`sync_point.py:95-101`). **Untyped**, per-connector convention.
- Optional AES-256-GCM field encryption exists (`:49-87`) but **only Outlook opts in** (`microsoft/outlook/connector.py:2019`). Dropbox cursors and Graph `deltaLink`s — which are replayable URLs — are stored **plaintext**.

**Two real defects here:**
1. `update_sync_point` is a full upsert-replace, not a merge (`sync_point.py:126`). Writing `{"nextLink": x}` mid-page therefore **erases the stored `deltaLink`** — see `onedrive/connector.py:1252-1256` and `sharepoint_online/connector.py:1291-1293`. A crash mid-pagination loses the baseline.
2. Dropbox writes the advanced cursor **after every page** (`dropbox/connector.py:1276-1279`), so a mid-page crash leaves a cursor advanced past work that was never applied. And on cursor invalidation the individual connector logs *"Dropbox Cursor Invalid/Expired ... Stopping sync."* and stops **without clearing the stale cursor** (`dropbox_individual/connector.py:945-949`) — it can never self-heal into a re-baseline.

### B3. Webhooks/push or polling? — **Polling only. Every push mechanism in the tree is dead code.**

This is the most significant gap between the marketing claim ("syncing in real time", "Real-Time or Scheduled Indexing") and the code.

- Dropbox: `.with_webhook_config(True, ["file.added","file.modified","file.deleted"])` at `sources/dropbox/connector.py:233` writes **connector-registry metadata only** (`connectors/core/registry/connector_builder.py:270-277`). There is **no Dropbox webhook HTTP route anywhere in the repo.**
- OneDrive: `class OneDriveSubscriptionManager` (`onedrive/connector.py:1899`, with `create`/`renew`/`delete` at `:1909`/`:1945`/`:1972`) — **never instantiated.** Grep for the class name returns only its definition.
- SharePoint: `class SharePointSubscriptionManager` (`sharepoint_online/connector.py:4907`) — **never instantiated.** No Graph notification endpoint exists.
- Polling interval: `.with_scheduled_config(True, 60)` → **60 minutes** default for Dropbox (`dropbox/connector.py:234-235`), OneDrive (`onedrive/connector.py:178-179`), SharePoint (`sharepoint_online/connector.py:493-494`). Scheduled by the Node crawling manager (`backend/nodejs/apps/src/modules/crawling_manager/utils/schedule_config_mapper.ts:43-69`).

So worst-case freshness on Dropbox/OneDrive/SharePoint is **one hour**, not real time.

### B4. Reconciliation scan? — **No generic one.** Three per-connector partial implementations.

1. **GitHub Teams path prune** — `sources/github_teams/repos.py:271-311` `_prune_deleted_paths`: `stale = {path: rec_id for path, rec_id in existing.items() if path not in walked_paths}` (`:288`), with a mass-delete safety valve (`:291-300`: refuses when `len(stale) > REPO_DELETE_VALVE_MIN_ABSOLUTE` **and** the stale fraction exceeds `REPO_DELETE_VALVE_MAX_FRACTION`), deepest-first ordering, then `on_records_deleted_cascade`. Plus `_reconcile_sha_moves` (`:473+`) which **promotes delete+add pairs into renames by blob SHA** — the single most thesis-aligned piece of code in the repo.
2. **Box group reconciliation** — `sources/box/connector.py:839-870` `_reconcile_deleted_groups`. Groups only, not records.
3. **Google Drive placeholder sweep** — `sources/google/drive/individual/connector.py:920-1000` `_sweep_placeholder_records`: BFS ancestor-closure backfill of stub parents. Fixes *missing ancestors*, not orphans.

**For Dropbox, OneDrive, SharePoint and Google Drive nothing ever compares the source listing to the indexed set.** There is no drift detection, no orphan sweep, no periodic full verification. Combined with B5, indexed-but-deleted Dropbox files persist forever.

### B5. How are deletions detected?

| Connector | Status |
|---|---|
| **Google Drive** | **Best.** `changes["removed"]` **and** `file.trashed` both handled — `google/drive/individual/connector.py:1209-1235` explicitly treats trashing as a delete. |
| **OneDrive** | Implemented via the Graph `deleted` facet — `onedrive/connector.py:291-303` → `RecordUpdate(is_deleted=True)`, resolved to the internal id before `on_record_deleted` (`:717-727`). |
| **SharePoint** | Same pattern — `sharepoint_online/connector.py:1341-1350`. |
| **Dropbox (both)** | **NOT IMPLEMENTED.** |

The Dropbox case deserves quoting, because it is not a subtlety — it is a `pass`:

```python
# sources/dropbox/connector.py:374-390
# 1. Handle Deleted Items (Deletion from db not implemented yet)
if isinstance(entry, DeletedMetadata):
    pass
```
with the whole `on_record_deleted` block commented out beneath it. Same in `sources/dropbox_individual/connector.py:424-450`. It is worse than a no-op: execution falls through to `tx_store.get_record_by_external_id(..., external_id=entry.id)` at `:404-408`, and `DeletedMetadata` has no `.id` in the Dropbox SDK, so it raises and the exception is swallowed by the generator's bare `except` (`:687-695`). `RecordUpdate(..., is_deleted=False, ...)` is the only value ever constructed (`:653`). The team connector also omits `include_deleted=True` on the first `files_list_folder` (`:1221-1226`). And even if it did fire, `:1313-1315` passes an **external** id where an internal `_key` is required.

**Deleting a file in Dropbox does not remove it from PipesHub. Ever.** No webhook, no delete handling, no reconciliation scan to catch it later. That is a permissions/compliance problem in an enterprise search product, not just a stale-data problem.

Two subtler delete losses on Microsoft: date and extension filters run **before** the `deleted`-facet check (`onedrive:282-303`, `sharepoint:1341-1350`), and Graph tombstones carry almost no metadata — so a tombstone that fails a filter silently drops the delete.

### B (bonus) — dead code found in the Dropbox connector

`sources/dropbox/connector.py:1060-1096` (`_sync_from_source`) and `:2896-2909` (`run_incremental_sync`) reference `self.record_sync_point`, an attribute **never defined** on the class (only `dropbox_cursor_sync_point`, `user_sync_point`, `user_group_sync_point` at `:284-286`). Line 2900 also calls a SyncPoint attribute as if it were a method. **Any call to `run_incremental_sync()` raises `AttributeError`.** Whatever is exercised in CI, it is not that path.

---

## E. PRACTICALITIES (code-side evidence)

### E2. Provider coverage — breadth is real, depth is very uneven

`config/constants/arangodb.py:31-95` defines **52 `Connectors` enum values** across **31 source directories** (`connectors/sources/`). The README's "50+ connectors" is counted from the enum, which inflates: Jira alone contributes four (`JIRA`, `JIRA_PERSONAL`, `JIRA_DATA_CENTER`, `JIRA_DATA_CENTER_PERSONAL`), and `CODING_SANDBOX` / `DATABASE_SANDBOX` / `IMAGE_GENERATION` / `ATTACHMENTS` / `UNKNOWN` are not connectors at all. Honest count of distinct third-party products: **~25-30.**

Depth, measured in Python LOC and in behavioural completeness:

| Connector | LOC | Delta | Deletes | Push | Verdict |
|---|---|---|---|---|---|
| `sources/microsoft` (OneDrive/SharePoint/Outlook/Teams) | 14,226 | Graph `/delta` ✅ | ✅ (facet, filter-order bug) | dead code | deep |
| `sources/google` (Drive/Gmail/Calendar) | 13,199 | `changes.list` ✅ | ✅ best-in-repo | — | deepest |
| `sources/slack` | 8,827 | — | — | — | deep |
| `sources/notion` | 6,606 | — | — | — | deep |
| **`sources/dropbox`** | **3,168** | cursor ✅ | ❌ **`pass`** | dead code | **shallow / broken** |
| `sources/box` | 2,747 | — | groups only | — | shallow |

**Dropbox specifically — the connector named in the brief — is the weakest file-provider in the tree**: deletions unimplemented, an undefined-attribute crash in `run_incremental_sync`, a cursor that cannot re-baseline after invalidation, no reconciliation scan, no webhook, and two `sharing_create_shared_link_with_settings` API calls *per entry* per sync (`sources/dropbox/connector.py:456-465`, `:533-536`) — which will rate-limit hard on a large account.

**SharePoint/OneDrive** are genuinely deep on the read path (Graph delta, sites, drives, lists, list items, pages, document libraries each get their own `Record` subclass at `models/entities.py:1893-1999`) but the `deltaLink`-clobbering replace bug (B2) and the never-instantiated subscription managers are real.

Verdict on "connector depth vs breadth": **breadth claims are substantiated in count but the tail is thin.** Google and Microsoft are production-grade. Dropbox is a demo.

### E3. Scale evidence — better than expected, and it is in the repo, not the marketing

- **Adaptive concurrency control**: `services/resource_governor/` with a `ResourceGovernor` + `AdmissionGate`, per-pool (`Pool.LIGHT_PARSE`, `Pool.INDEX`), CPU/memory-probe driven.
- `tests/integration/test_small_record_scaling.py` — drives **2,000 synthetic small records** (the Jira/Confluence `application/blocks` shape) through a real governor, asserting demand is proven by accumulated `permit_seconds`/`blocked_acquires` rather than point-sampled `in_use`. The docstring names two specific regression defects it guards.
- `tests/integration/test_indexing_backpressure_e2e.py`, `test_adaptive_concurrency_pressure.py`.
- `loadtest/` — a real Locust + py-spy harness (`perftest.sh`, `locustfile_play.py`, `instrument.sh`, `resource_sampler.sh`, `aggregate.py`) measuring "throughput, turn latency, CPU, memory and backend call latency". Probes are injected into the running container and removed again.
- Tiered cost routing: `classify(extension, mime_type)` → tier, feeding pool selection (`events/events.py:718-721`).
- Vector-store contract tests across all three backends (`tests/integration/vector_db/test_contract_integration.py`, plus qdrant/opensearch/redis suites).

What is **absent**: any published corpus-size benchmark, any documented tested ceiling, any statement of documents-per-hour. The tooling to measure it exists; the numbers are not in the repo.

### E — documentation reality check

The public docs at https://docs.pipeshub.com are **thin**: per `https://docs.pipeshub.com/llms.txt` the entire site is ~15 pages, mostly MCP client setup (Cursor, Claude Code, Claude Desktop, Gemini CLI), plus introduction/quickstart/onboarding/connectors-overview/enterprise-search/deployment. **There is no public documentation page on sync, incremental indexing, deletion, deduplication, architecture, or scaling.** A WebFetch of the docs index confirms the only sync-adjacent claim is the one-liner *"Real-Time or Scheduled Indexing — Index data as it flows or schedule it to run exactly when you need."* — which B3 shows is polling-only for the major file providers.

The *real* documentation is in-repo and it is good: `CONNECTOR_INTEGRATION_PLAYBOOK.md` (1,851 lines, with mermaid architecture and sequence diagrams, graph-model walkthrough, per-step Python and frontend instructions, pitfalls), `AGENTS.md` (81 lines, layout + the pluggable-storage rule with an env/backend/interface table), `CLAUDE.md` (143 lines, PR-review guide), `CONTRIBUTING.md` (538 lines). Service topology from `AGENTS.md`: connectors `:8088`, indexing `:8091`, query `:8000`, docling `:8081`, embedding `:8002`, parsing `:8092`, extraction `:8093`, Node `:3000`.

That asymmetry — excellent internal docs, thin public docs — is the signature of a team building fast for itself, not a project optimising for external adoption.

### E1. License, self-hostability, maintenance health — a real project, not a marketing shell, but a young and unstable one

**License:** Apache-2.0, verified in `LICENSE`. Uniformly applied — a grep for `ee/` or `enterprise/` directory boundaries across all 5,914 tracked paths finds no enterprise-licensed subtree (the one hit, `app/agents/actions/google/enterprise/enterprise.py`, is a Google Workspace Admin action). Self-hosting is genuinely supported: `deployment/docker-compose/install.sh` and a `deployment/helm/pipeshub-ai` chart.

**Health metrics** (GitHub API, 2026-08-21):

| | |
|---|---|
| Created | **2025-03-06** (~17 months old) |
| Stars | **3,668** · Forks 545 · **true watchers (subscribers): 19** |
| Commits on `main` | **2,657**, most recent 2026-08-21 |
| Contributors | **50** (2,656 commits) |
| Concentration | top 5 = **51.9%**, top 10 = **75.6%**; **26 of 50 have ≤3 commits**, 17 have exactly 1 |
| Releases | **15**, first ~8 months after creation |
| Latest release | **v0.6.0, 2026-08-10** |
| Issues | **50 open / 147 closed** |
| PRs | **70 open / 2,764 closed** |
| Languages | Python 78.6%, TypeScript 20.6% |
| Discussions | **7 total, ever. 6 of them have zero replies.** |

**Commit cadence** is genuinely high and sustained — 87 to 268 commits/month every month for the last 13 months, peaking Apr–May 2026 (268, 257). 2,764 merged PRs is not a marketing shell.

**Honest read.** This is a *real, well-engineered, fast-moving, company-driven* project, and it is *not* a mature product.

- **Company-driven, not community-governed.** Roughly half of all commits come from ~5 identifiable PipesHub employees (`vishwjeet-pawar03`, `rish664`, `rish231294`, `abhishek-pipeshub`, `rohilbansal-pipeshub`, `abhishekgml1991` — several with `company: Pipeshub` on their profiles; the same accounts triage and close issues). `gh api orgs/pipeshub-ai/members` is empty. The 26 single-digit contributors are drive-by fixes. If the company stops, the project stops.
- **19 true watchers against 3,668 stars** is the tell. Stars are cheap (Trendshift badge, 12 translated READMEs, a "700+ Discord developers" growth pitch). Nineteen people care enough to get notifications. Seven discussions ever, six unanswered.
- **No 1.0, ever.** v0.6.0 after 17 months. The README's own installer example references `--version 0.7.0`, which does not exist as a release.
- **Open-core gating is real and is not visible in the repo.** pipeshub.com/pricing gates Community to a **"CORE SET"** of connectors vs Enterprise's **"50+"**, and — this is the notable one — gates *permission fidelity*: "All connectors permission-aware: **STANDARD** (Community) vs **FULL** (Enterprise)". Also Enterprise-only: multi-tenancy, SSO+SCIM, RBAC, audit logs, webhooks, observability, air-gapped deployment. Since the repo has no enterprise subtree, either the gating is delivered out-of-tree or the pricing table overstates the split. Either way, "fully open-source, 50+ connectors out of the box" in the README and "50+ connectors = Enterprise" on the pricing page cannot both be true.
- **Heavy AI-assisted development** (`.claude/`, `.gemini/`, `AGENTS.md`, `CLAUDE.md` at root). Not a criticism — the code quality is good and the comments are unusually explanatory — but it explains the volume/velocity and some of the dead code (unused subscription managers, undefined attributes) that a slower human process would have caught.

**Verdict: a real project riding a marketing wave.** Both halves are true. The engineering is serious; the maturity claims are ahead of the code.

### E4. Issue/discussion search — what the tracker says, with numbers

I searched issues (`is:issue`, all states) for every term in the brief. The pattern is stark: **the tracker contains no engagement with rename/move/dedup as sync-correctness problems, and a dense open cluster showing that delete propagation, incremental sync, and reindex recovery are broken in the shipped release.**

**Silence where our thesis lives:**
- `"moved"` → **0 issues.** `"dedup"` → **0 issues.** `"duplicate"` → 3, none about record dedup (#2947 is LLM JSON parsing).
- `"rename"` → 3, and the only relevant one is a **UI affordance** request: **#1213** *"[BUG] [Connector UI] missing rename and delete action"* — body is two screenshots and the line *"Where is rename and delete action?"* Nobody has ever filed an issue about a source-side rename or move being mishandled.
- `"dropbox"` → 3 hits, **zero bug reports.** #608 "add dropbox code generator", #678 "Box Connector", #2701 incidental. Nobody is using the Dropbox connector hard enough to have noticed that deletions are a `pass`.
- `"million"` / `"throughput"` / `"100k"` / `"customer"` → **0 issues each.**

**Noise exactly where the code is weak** — all of these are open, and most were filed in August 2026:

- **#2842** (open, 2026-07-30) *"Local FS: every sync is a full destructive re-embed, and a mid-backlog restart silently drops the queue"* — quoting the reporter: *"`run_incremental_sync()` (~line 2242-2243) simply calls `run_sync()` — **so there is no actual incremental path**"*; *"`_reset_existing_records` iterates over **every** `ProgressStatus`, including `COMPLETED` … **There is no mtime/hash-based diff against what's already indexed.**"* Environment: ~600 PDFs. Sole maintainer reply, 2026-08-02: *"Thanks for raising this bug. We are working on it."* Still open three weeks later. **This is our exact thesis, reported by a user, unfixed.**
- **#2993** (open, 2026-08-18) *"Indexing eligibility stamped at sync time is never re-evaluated on config change"* — *"**97% of the corpus silently unindexed for days while every dashboard and settings screen looked correct.** We found it only by querying ArangoDB's `records` collection directly"*. ~1,510 of ~1,550 records stuck at `AUTO_INDEX_OFF`.
- **#2799** (open, 2026-07-25) *"Records can be stranded in non-terminal indexing states with no recovery path"* — *"a Jira attachment … sat in `QUEUED` from **2025-11-22 until 2026-07-25** (~8 months)"*. Root cause named as **non-atomic dual write** between the graph write and the event publish.
- **#2990** (open, 2026-08-18) *"Notion connector: reindex_records() is an unimplemented stub — Manual index silently no-ops and strands records"* — quotes the source `# TODO: Implement reindex logic`. *"So the button both no-ops AND makes things worse."*
- **#3008** (open, 2026-08-19) *"Folder/record delete commits the graph deletion before publishing the vector-cleanup event — a broker hiccup permanently orphans embeddings and misreports the result"* — *"the folder and all its descendant records are already hard-deleted from the graph by the time `_publish_delete_events` runs… the API reports the delete as FAILED even though the graph data is already permanently gone."* A fix commit landed 2026-08-20.
- **#3043** (open, **filed 2026-08-21, the day I read the repo**) *"Incremental connector deletions don't publish deleteRecord events for vector cleanup"* — *"`DataSourceEntitiesProcessor.on_record_deleted()` currently removes the GraphDB record without retrieving its virtualRecordId or publishing the same event. I traced this through a few connector deletion paths (**including Google Drive, OneDrive and Postgres**)."* **So source-side incremental deletes on Drive and OneDrive leave orphaned embeddings right now** — which qualifies the clean `_publish_delete_events` design I described in C3: that path is used by the *cascade* delete, not by the per-record incremental delete.
- **#2994** (open) *"Notion full sync terminates after ~2 search batches — 40 of 1,175 search-visible pages synced, reported as success"* — *"**~95% of a workspace never syncs content, the UI reports success, and nothing surfaces the gap.**"*
- **#2991** (open) Notion permission pagination infinite loop — *"the **same** `start_cursor` value was fetched **817 times in one 5-minute window** … repeating for **5+ hours**"*, and *"Restarting the container does not help — the loop resumes from the stored sync point immediately."*
- **#2992** (open) *"Redis indexing consumer: failed handlers never dead-letter — poison messages redelivered 800+ times freeze all indexing"* — *"**Four bad files froze all indexing for the deployment**"*; the poison set was a **1.9 GB `.pptx`** (twice), a 27 MB PDF, and a 1.8 MB PDF.
- **#2997** (open, 2026-08-19) connector HTTP timeouts silently swallowed — *"we logged **7,385** failures"*; *"The sync 'completed successfully' — with **~86% of pages left at `externalRevisionId: \"temporary\"`**"*; and the damning line: *"**We run this patch on a fork**"* because the fix hadn't landed upstream. Their walk previously *"stranded 2,098 of 2,433 records"*.
- **#1409** (open since 2026-02-01, 14 comments — the longest thread in the tracker) SharePoint connector broken + **permission leak**. Maintainer diagnosis: *"it seems your Sharepoint is in Europe whereas current connector code **assumed US**."* Reporter: *"all users can view and download the indexed files regardless of their role"* and *"**With over 10,000 files spread across 100+ sites**, it's not feasible for us to audit and confirm on a file-by-file basis."* Marked fixed in 0.2.0, reopened on substance, maintainer conceded 2026-02-19: *"Scenario 1. We are working on a fix for this issue."* **Still open six months later.**
- **#1549** (closed) SharePoint Online, 200 sites / 400 users — *"two other users—who have the same or even higher permissions in SharePoint—cannot see any libraries or files in Pipeshub at all."*
- **#1264** (closed) indexing service kept consuming Kafka for a deleted connector at **offset 50,000+**.
- **Discussion #3021** (2026-08-20, **0 replies**): *"plans or best practices for adding asynchronous queue-based batching with exponential backoffs to handle upstream API rate limits during **massive initial ingestions**?"* — unanswered.

**Largest corpus anyone reports running is ~10,000 files** (#1409). The load-test harness's own documented example is `./perftest.sh baseline 8 300` — **8 concurrent users, 300 seconds.** No committed benchmark results, no document-count claim, no named customer deployment anywhere in the repo, README, or issues. The failure modes being reported at 1k–10k scale are precisely the ones that compound at 100k+.

---

## F. VERDICT

### F1. Does PipesHub solve durable file identity? — **PARTIALLY.** Three of six tests pass, three fail.

| Test | Result | Strongest evidence |
|---|---|---|
| A1 durable id | **PASS** | `external_record_id` keys records; `virtual_record_id` keys derived work (`models/entities.py:216`, `:230`) |
| A2 rename | **PASS** | `record.id = existing_record.id` + revision gate means no re-index event at all (`data_source_entities_processor.py:976`, `:1014-1035`); `on_record_metadata_update` → `_preserve_indexing_state` (`:1242-1255`) |
| A3 move | **PASS** | same, plus `on_records_moved` for path-keyed providers: *"the existing DB vertex is reused (same `id`) … a pure rename without content change produces no re-index event"* (`:1257-1275`) |
| A4 folder rename | **PARTIAL** | tree is id-linked so no subtree rewrite needed; but descendant `FileRecord.path` is never rewritten, and no bulk metadata operation exists — cost is N per-record round-trips |
| A5 delete→restore | **FAIL** | hard delete everywhere. `delete_records_and_relations`'s `hard_delete` flag only changes a log string (`arango_http_provider.py:7407`, `:7498`); `isDeleted` exists in schema and is **never set by any connector**; scope-exit = delete (integration test TC-FF-004/006) |
| A6 duplicate | **PASS** | MD5 → adopt vrid + `copy_document_relationships`, skip parse and embed (`events/events.py:466-490`); refcounted on delete (`modules/indexing/run.py:100-115`) |

**The strongest single piece of evidence for the PASS side** is the `on_records_moved` docstring, which states our thesis as a design goal and implements it:

> *"For each move the existing DB vertex is reused (same `id`), avoiding a delete-and-recreate cycle. The parent-child edge is re-pointed to the new parent. A `updateRecord` Kafka event (triggering re-indexing) is emitted **only** when the blob SHA changed; a pure rename without content change produces no re-index event, which avoids redundant embedding work."*
> — `connectors/core/base/data_processor/data_source_entities_processor.py:1266-1272`

Add `_reconcile_sha_moves` (`sources/github_teams/repos.py:473+`), which **promotes delete+add pairs into renames by matching blob SHA against the previously indexed record's `external_revision_id`** — that is content-identity-based move detection, done properly, for one connector.

**The strongest single piece of evidence for the FAIL side** is that the entire product has no tombstone. `hard_delete: bool = False` is a parameter that does nothing. `isDeleted` is a schema field no code writes. And the fifteen ordered live integration tests in `integration-tests/connectors/google_drive_individual/` establish that **"left my sync scope" is implemented as "was deleted"**, cascading through the subtree (TC-FF-006), with move-back implemented as a fresh sync (TC-FF-005). Narrow a `folder_ids` filter and widen it again — which TC-FF-013/014/015 explicitly test as supported behaviour — and you have paid for the whole corpus twice.

**The honest summary of the gap:** PipesHub solved *stability* (identity survives metadata churn) and *sharing* (identical bytes processed once, refcounted). It did not solve *durability* (identity surviving absence). Its model has no concept of a record that existed, doesn't now, and might again. Every disappearance is terminal.

### F2. Use it instead of building? Use it as a component?

**Instead of building: no.** Not because the identity model is bad — it is better than I expected — but because the surrounding sync layer is not trustworthy at the thing we care about, and the gaps are structural rather than cosmetic:

- Deleting a file in **Dropbox never removes it from PipesHub** (`sources/dropbox/connector.py:374-390` is a literal `pass`), with no reconciliation scan to catch it later (B4). In an enterprise search product that is a permissions problem, not a staleness problem.
- Push notification is **dead code on every file provider** — `OneDriveSubscriptionManager` and `SharePointSubscriptionManager` are defined and never instantiated; the Dropbox webhook config writes registry metadata to nowhere. Real freshness ceiling is the 60-minute poll.
- **No generic reconciliation/orphan scan exists** for Dropbox, OneDrive, SharePoint, or Google Drive. Nothing ever compares source state to indexed state.
- The open August-2026 issue cluster (#2842, #2993, #2990, #2799, #2997, #3043) shows a team currently discovering, one connector at a time, the class of problems we are designing around from the start — and #2997's reporter is running a private fork because upstream is behind.
- Adoption cost: 7 Python services + Node + 6 stateful backends, no 1.0, 19 true watchers, permission fidelity gated to Enterprise on the vendor's own pricing page.

**As a component: two things are worth taking, and neither is code.**

1. **The `virtual_record_id` pattern.** Split identity from derived-work identity, let N records point at one artefact set, refcount it on delete. That is a good idea we should adopt and can improve on trivially — make it the content hash rather than a UUID reached *via* the content hash, and it becomes a genuine content-addressed store that survives the last record's deletion. That single change turns their A6 pass into an A5 pass too.
2. **The revision-gate discipline.** `if record.external_revision_id != existing.external_revision_id` as the *only* trigger for republishing an index event, with the comment explaining the bug it fixed (*"Resetting unconditionally made every full re-sync re-embed the entire already-indexed set"*). Cheap, correct, and the thing most systems get wrong.

Worth reading for reference implementations: their block-level reconciliation diff (`modules/reconciliation/service.py` + `modules/transformers/pipeline.py:26-97`), their sync-point abstraction (`connectors/core/base/sync_point/sync_point.py` — including its full-replace bug as a warning), and `_reconcile_sha_moves`.

**Not worth taking:** the connector implementations (per-provider, 3k–14k LOC each, uneven quality), the 18k-line graph provider, or the dual Arango/Neo4j abstraction.

### F3. The one thing it does better than a from-scratch design

**Content deduplication with reference counting, wired all the way through the pipeline.**

Not the idea — the *plumbing*. When a duplicate is found, PipesHub does not merely skip re-embedding: it adopts the twin's `virtualRecordId`, its `summaryDocumentId`, its `indexingStatus` **and** copies its graph relationships (`copy_document_relationships`, `events/events.py:485-490`); it defers to an in-flight twin instead of racing it (`:494-507`); it normalises HTML through BeautifulSoup and canonicalises JSON blocks before hashing so cosmetic churn doesn't defeat the hash (`:355-407`); and it refuses to garbage-collect the shared vectors while any record still references them, *including on exception* — *"Skipping this ID to avoid accidental data loss"* (`modules/indexing/run.py:100-123`).

Getting every one of those five details right is more work than the design suggests, and a from-scratch effort would likely ship two of them and discover the other three in production.

---

## Is the "Glean alternative" positioning substantiated, or is the 2026 roundup coverage promotional?

**Both, and the split is clean: the *capability* claim is substantiated by the code; the *maturity* claim is promotional.**

**Substantiated.** There is a lot of real product here and nobody should dismiss it. 2,657 commits, 2,764 merged PRs, 13 straight months of 87–268 commits, ~25-30 genuine third-party integrations, permission-aware retrieval with source ACL propagation, block-level citations, a knowledge graph that is actually a graph, a swappable vector store with contract tests across three backends, a swappable graph store, block-level reconciliation diffing, an adaptive resource governor with a 2,000-record scaling test, a Locust load harness, fifteen ordered live-API integration tests per connector, an in-house agent framework, and a 1,851-line connector playbook. Apache-2.0 throughout, genuinely self-hostable. Compared to a typical "open-source Glean alternative" this is a serious codebase, and Google Drive and Microsoft 365 are production-grade on the read path.

**Promotional.** The specific claims that the roundups repeat do not survive contact with the source:

- **"50+ connectors"** — 52 *enum values* over 31 source directories; Jira contributes four of them and five aren't connectors. Honest count ~25-30. And the vendor's own pricing page sells "50+ connectors" as the **Enterprise** upgrade over a Community **"CORE SET"**, which directly contradicts the README's "50+ connectors … out of the box" under Apache-2.0.
- **"Real-time sync" / "syncing in real time"** — **false for every file provider.** Polling at a 60-minute default. Every push mechanism in the tree (`OneDriveSubscriptionManager`, `SharePointSubscriptionManager`, Dropbox webhook config) is dead code that is never instantiated or routed.
- **"Permissions inherited from the source app"** — implemented, but issue **#1409** (open since February, 14 comments) is an unresolved report of the opposite: *"all users can view and download the indexed files regardless of their role"* on SharePoint, and the pricing page gates permission fidelity as **STANDARD** (Community) vs **FULL** (Enterprise). A permission-aware search product with an open permission-leak report and tiered permission fidelity is not a Glean substitute for anyone who needs it to be one.
- **"Production Kubernetes with HA defaults ✅"** on the roadmap — `deployment/` is Compose-first and the README quickstart is Compose only.
- **Scale** — no published benchmark, no document-count claim, no named deployment. Largest corpus in any issue is ~10,000 files, and that issue is about the connector not working. The load-test example is 8 users.

**Plainly:** PipesHub is a real, fast-moving, well-engineered *early-stage* product that a small company is building in the open, and the 2026 "one of two genuine open-source Glean alternatives" framing is doing work the code has not yet earned. It is v0.6.0 with 19 watchers, 50 open issues clustered on sync correctness, and a Dropbox connector whose delete handler is the word `pass`. Trendshift badges, 12 translated READMEs, and a cloud waitlist for a product that doesn't exist are growth engineering; they are the reason it appears in roundups. The engineering is not fake. The readiness is.

**Are we redundant? No.** They pass the rename and move tests — we should stop treating those as the differentiator and say so honestly. But they hard-delete with no tombstone anywhere in the product, they have no reconciliation scan on any major file provider, they treat scope-exit as deletion and cascade it through subtrees, and their content-dedup artefacts die with the last record that points at them. The unsolved half of our thesis — **identity that survives absence** — is untouched, and their own users are filing it as bugs (#2842, #3043) faster than it is being fixed.
