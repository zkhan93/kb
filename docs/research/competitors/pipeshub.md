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

### A2. THE RENAME TEST — identity survives; derived work survives

A rename arrives from the provider as a change/delta on the same object id. Nothing in the record-key derivation uses the name: `Record.to_arango_base_record()` (`entities.py:341`) writes `_key = self.id`. So the row survives and keeps its vrid.

Whether derived work is recomputed depends on the MD5 path. On rename, bytes are unchanged, so:
- the record is re-fetched and re-hashed;
- `md5Checksum` matches the stored value → no update;
- `find_duplicate_records` excludes the record itself (`arango_http_provider.py:18190` `AND record._key != @record_key`), so if no *other* record shares those bytes it returns empty → `_check_duplicate_by_md5` returns `False` → **full parse + embed runs again**.

This is the sharp edge. **PipesHub does not short-circuit an unchanged-content update against the record's own prior state.** The self-exclusion in the duplicate query means a record whose content is byte-identical to its own last indexed version is not recognised as unchanged by that mechanism.

What partially saves it is **block-level reconciliation** (`backend/python/app/modules/transformers/pipeline.py:26-97`). On `UPDATE_RECORD`/`REINDEX_RECORD`, for mime types in `RECONCILIATION_ENABLED_MIME_TYPES` / `RECONCILIATION_ENABLED_EXTENSIONS`, the vrid is retained when exactly one record uses it, the previous block metadata is fetched from blob storage, and `ReconciliationService.compute_diff` returns `blocks_to_index_ids` / `block_ids_to_delete` / `unchanged_id_map`; unchanged block ids are preserved via `apply_preserved_ids`. So embeddings for unchanged blocks are **not** recomputed.

Net rename cost:
- **Re-download + re-parse (incl. LLM table enrichment, VLM OCR): YES, paid again.**
- **Re-embed: NO for reconciliation-enabled types (block diff is empty). YES for everything else.**
- **Row identity, permissions, graph edges, citations: preserved.**

So: renames don't destroy derived work, but they aren't free either — the expensive parse stage re-runs. The saving is at the embedding layer only, and only for whitelisted types.

Also note the guard at `events.py:686-701`: if **more than one** record shares the vrid (the N:1 dedup case), the updating record is given a **brand-new vrid** and *all* blocks are re-indexed. So a file that was deduped against a twin loses its reconciliation fast-path the moment it is touched.

### A3. THE MOVE TEST — identity survives, cheaper than rename in principle

Move = parent change. Parentage is stored as data on the record (`parent_external_record_id` → `externalParentId`, `parent_record_id`, `parent_node_id`, `entities.py:220`, `:263-265`, `:353`) and as graph edges in `RECORD_RELATIONS`. Moving updates those fields/edges; `_key` is untouched.

`FileRecord.path` (`entities.py:430`) and `local_fs_relative_path` (`:431`) *are* stored, so a move does dirty a denormalised path string on that one row.

Same caveat as A2: whether the move triggers a re-parse depends on whether the connector emits `UPDATE_RECORD` with content. Nothing in `events.py` distinguishes "metadata-only change" from "content change" — the discriminator is the MD5 comparison, which happens *after* the content has already been downloaded and hashed. There is no cheap metadata-only update path in the indexing consumer.

### A4. THE FOLDER-RENAME TEST — the weakest point

There is no subtree-rewrite operation for a rename. The evidence:

- Descendant→ancestor linkage is by id (`parentNodeId`, `externalParentId`, `RECORD_RELATIONS` edges), so **children do not need rewriting** — good, and better than a path-prefix design.
- But `FileRecord.path` is a stored denormalised string on every descendant `FileRecord`, and there is **no code that rewrites descendant `path` values when an ancestor is renamed**. Grep for a subtree path-update: none found. So `path` silently goes stale for the 1000 descendants.
- Deletion *does* have a recursive operation — `delete_records_recursive(record_ids, connector_id)` at `backend/python/app/connectors/core/base/data_store/graph_data_store.py:272` — so the codebase understands subtrees; it just doesn't apply that to renames.
- `Record.is_placeholder` (`entities.py:258`) exists for "stub parent created for a not-yet-synced or out-of-scope ancestor; reconciled when the real record syncs" — evidence they've thought about hierarchy edge cases.

What actually happens on folder rename therefore depends entirely on the connector's delta feed. If the provider's delta (Graph delta, Drive changes, Dropbox list_folder/continue) re-emits all 1000 descendants — which Dropbox and MS Graph both do for a folder move — each descendant is re-fetched, re-hashed and re-parsed. **1000 files renamed → up to 1000 re-parses**, salvaged only at the embedding layer by block reconciliation. Not a bulk metadata operation.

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

### C3. Tombstones or hard deletes — HARD DELETES
See A5. Schema has `isDeleted` / `isDeletedAtSource`; the connector delete path does not use them. `delete_records_and_relations`'s `hard_delete` parameter is inert.

---

## D. ARCHITECTURE

### D1. Is derived work cached by content hash, or tied to a document row? — Tied to a `virtual_record_id`, which is *assigned* by content hash
The clean answer: derived work is keyed by vrid; vrid is a UUID reached through an MD5 lookup. It is one indirection short of content-addressed. Practical consequences:
- Two records with identical bytes share one set of blocks/vectors/summary. ✅
- A record's own unchanged bytes across an update do **not** hit the dedup path (self-exclusion, A2), so the parse is re-paid. ❌
- Deleting the last record holding a vrid destroys the derived work; there is no content-keyed cache to fall back on. ❌
- No content-hash→artefact table exists; `store_virtual_record_mapping` maps vrid→storage document id, and md5 lives only as a record field with an index (`neo4j_provider.py:380-383` creates an index on `n.md5Checksum` explicitly labelled "duplicate detection").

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

