# Vision

> **A federated document-intelligence platform: connect to any storage provider, maintain a durable, source-independent identity for every document, and enrich them with local AI — without ever touching the originals.**

The system of record stays where it is (Dropbox, SharePoint, Nextcloud, SFTP…).
We are the **system of reference**: the live, searchable, enriched catalogue *about* all of it.

---

## 1. The problem

Documents live scattered across storage providers — Dropbox, SharePoint, Confluence, WebDAV/Nextcloud, SFTP, S3. Finding anything means remembering *where* it is and *what it was called*. Existing tools each miss the mark:

- **Enterprise search (Glean, Coveo, Microsoft Search)** — has the connectors, but SaaS-only: your documents flow through their cloud, priced per seat.
- **Open-source RAG tools (Onyx, AnythingLLM)** — built backwards: one-shot "dump files into a vector DB." A renamed file is a new file; derived work is thrown away.
- **ECM (M-Files, Alfresco)** — wants to *own* the repository, not sit beside it.
- **Personal DMS (Paperless-ngx)** — ingests and owns your files; single source, no federation.

The near-empty quadrant — and our product — is: **self-hosted + source-agnostic + durable identity + AI enrichment as plugins.**

The axis that is genuinely empty is **durable identity and history** — absent
from every product surveyed, self-hosted or not, verified by schema enumeration.
Self-hosted + source-agnostic is *not* empty: Atolio, Elastic and Vectara all
occupy it. So the defensible positioning is **self-hosted + durable identity +
history as a first-class surface**.

One occupant of the deployment quadrant, found by research: **Atolio** genuinely ships self-hosted and
air-gapped, with no content egress and customer-supplied models. But it publishes
*nothing* on identity, rename/move semantics, or history, and its AWS Marketplace
floor is **$10,000/month**. The deployment boundary being someone's entire
commercial wedge is validation that the boundary matters.

## 2. What we are building (and what we are not)

**The core product is not RAG.** It is a **durable file-intelligence indexer** — a Git-like metadata/content database for documents, with an extensible enrichment pipeline. Chat, vector search, and PageIndex are add-ons that plug into it; they are not the foundation.

The founding rule everything follows from:

> **A file's identity must be independent of its current path, filename, or provider.**

And the distinction that makes it a product rather than a preference:

> **Identity by *observation*, not by *interception*.**

Every system that gets identity right today is the repository that mints the ids — it sees the rename because it *performed* the rename. Nextcloud is the clean example. Rename a file through Nextcloud and `oc:fileid` survives, carrying its embeddings with it. Rename the same file directly on the underlying storage, and the admin manual is blunt:

> "the scanner cannot reliably detect that an entry was renamed. It sees the old name as deleted and the new name as a newly created entry. This causes metadata loss: all shares, tags, comments, and activity history associated with the old entry are permanently deleted from Nextcloud's database… If users rename files or folders directly on the external storage (outside Nextcloud), that metadata loss is **unavoidable**."

We never own the write path. Reconstructing identity from observation alone is the problem this platform exists to solve — and the reason the gap is structural rather than accidental.

A rename, a move, even a migration to a different storage provider must never destroy the expensive intelligence we've derived — summaries, extracted text, page indexes, embeddings, history.

### Non-goals

- We do not modify, move, or tag files in source systems. **Read-only, always** (v1; a reviewed write-back action may come much later).
- We do not replace the storage provider, the chat UI (Open WebUI), or the LLM runtime (Ollama).
- We do not send document content to external services. Everything — extraction, OCR, summarization, embeddings — runs locally.

## 3. Architecture: two layers, one membrane

```
Dropbox / SharePoint / Confluence / WebDAV / SFTP / S3 / …
        ↓
┌──────────────────────────────────────────────┐
│  LAYER 1 — Integration layer                 │
│  Pluggable connectors + change detection     │
│  Emits: unified raw source events            │
└──────────────────────────────────────────────┘
        ↓  SourceObjectDiscovered / Modified / Moved / Deleted / Restored
┌──────────────────────────────────────────────┐
│  IDENTITY ENGINE (the membrane)              │
│  Resolves raw events → canonical documents   │
└──────────────────────────────────────────────┘
        ↓  DocumentCreated / DocumentMoved / ContentChanged / DocumentDeleted
┌──────────────────────────────────────────────┐
│  LAYER 2 — Knowledgebase                     │
│  Canonical registry · versions · enrichment  │
│  pipeline · retrieval · API                  │
└──────────────────────────────────────────────┘
        ↓
Search API / MCP / OpenAPI → Open WebUI, agents, custom UI
```

### Layer 1 — Integration layer

Connectors are **dumb and cheap to write**. The entire contract:

```
list_changes(cursor)      get_object(id)       get_content(id)
get_metadata(id)          get_permissions(id)  resolve_path(id)
+ a capability declaration (see §5)
```

A connector enumerates, diffs against a cursor, fetches bytes, and emits raw observations in a unified schema. It holds **no knowledge of the registry** — that's what keeps new providers a weekend of work, not a project.

### The identity engine

Lives on the knowledgebase side (it needs the registry's history). Absorbs provider asymmetry:

- Provider has stable IDs → *same ID, new path = move*. Direct resolution.
- Provider has nothing (SFTP) → *same content hash, old path gone, new path appeared = probable move*. Heuristic resolution.

| Observation | Resolution |
|---|---|
| same object ID, same hash, new name | **Rename** → metadata update only |
| same object ID, same hash, new parent | **Move** → hierarchy update only |
| same object ID, different hash | **Edit** → new content version, rerun processors |
| object disappears | **Delete** → tombstone; intelligence retained |
| known content reappears | **Restore** → reactivate, history intact |
| same hash at another path/source | **Duplicate** → link, reuse processing |

### Layer 2 — Knowledgebase

- **Canonical registry** — `documents`, `document_locations`, `document_versions`. Everything hangs off a platform-issued `document_id`, never a path.
- **Content Object model** — `File Identity → Content Version → Content Object → Derived Artifacts`. Renames and moves have *nothing to do* with derived artifacts. Identical content anywhere (even across providers) shares one Content Object and its processing.
- **Processors as plugins** — Extract (Docling, Tika fallback, OCR, Whisper), Summary, Metadata/Entities, PageIndex, Embeddings, Thumbnail. Each declares dependencies; the platform runs the DAG. Outputs are immutable and cached by `content_hash + processor + processor_version + config_hash` — upgrade the summarizer without re-running OCR.
- **Document Cards** — one derived intelligence page per document: summaries, controlled-taxonomy category, keywords, people/orgs, important dates, outline, related documents, source link.
- **Two-level retrieval** — document-level (title/summary/entity embeddings + FTS: *which* files) narrowing to within-document (PageIndex tree / section chunks: *where inside*). Never one giant chunk soup.
- **Deletion = tombstone, never `DELETE`** — the system can answer "where did that old lease go?"

## 4. Design rules (condensed)

1. Identity is a platform UUID; enrichment hangs off `document_id`, never a filename.
2. Separate *object changed* from *content changed* — only real content changes trigger reprocessing.
3. Keep version history; artifacts belong to a version.
4. Preprocessing is plugins declaring dependencies (a DAG), not a hardcoded pipeline.
5. Processing outputs are immutable and cacheable by content hash.
6. Content Objects decouple bytes from locations; dedup is free.
7. Source sync is a first-class subsystem: cursors, change feeds where available, reconciliation scans always.
8. Everything internal is an event; downstream systems subscribe.
9. Deletions are tombstones.
10. Vector DBs, PageIndex, knowledge graphs, Open WebUI — all **add-ons** outside the platform boundary.

## 5. Providers and the capability model

"Integrates with anything" is honest because the connector interface is the platform's **only** contract with the outside world. Providers differ on exactly three axes, declared per connector:

| Provider | Stable ID | Change feed | Hash w/o download | Tier |
|---|---|---|---|---|
| **Dropbox** | ✓ | ✓ cursor + longpoll/webhook | ✓ `content_hash` | 1 |
| SharePoint / OneDrive | ✓ | ✓ Graph delta | ✓ | 1 |
| Google Drive | ✓ | ✓ changes + push | ✓ | 1 |
| Box | ✓ | ✓ events | ✓ | 1 |
| Confluence | ✓ | partial (CQL) | ✗ | 2 |
| S3 / MinIO | key only | ✓ notifications | ✓ (ETag) | 2 |
| Nextcloud (WebDAV) | ~ `oc:fileid` [^nc] | weak (scan) | ✗ | 2 |
| OpenCloud (WebDAV) | ~ per-space [^oc] | weak (scan) | ✗ | 2 |
| Plain WebDAV / SFTP | ✗ | ✗ | ✗ | 3 |

[^nc]: Survives renames made *through* Nextcloud; lost for out-of-band renames (vendor-documented, above). Also not path-unique — the same file mounted at several paths reports one `oc:fileid` — so key on `(fileid, mount)`. Note too that Nextcloud has shipped **no Dropbox or Google Drive backend since v13** (Dropbox removed when API v1 was retired), so its external storage cannot serve as a connector layer for our primary corpus.

[^oc]: Resource ids embed the space: `storageid$spaceid!opaqueid`. Cross-space moves are refused outright (`errtypes.NotSupported`), and the web UI silently degrades MOVE to COPY *without removing the source* — yielding a broken reference and a duplicate.

The identity engine picks its resolution strategy from the declared tier. Tier 1 is thin translation; tier 3 exercises the full heuristic machinery.

**Stable ids are container-scoped on every provider we target** — SharePoint per drive, Dropbox per namespace, OpenCloud per space. A move across that boundary arrives as an unrelated delete plus create with no correlation key, so hash pairing runs for every provider, not only tier 3.

### Dropbox first

Our primary corpus (investor documents) lives in Dropbox — and Dropbox is the best-case provider: stable IDs, a true delta cursor, longpoll/webhooks for near-real-time sync, and a documented content hash. Known wrinkles to design for: deletes arrive by path (need path→id fallback), non-downloadable cloud files need `/files/export`, team namespaces must be part of source identity, short-lived tokens need a refresh lifecycle, per-source rate-limit backoff.

**Guardrail:** immediately after Dropbox, build the **local-folder connector** — the capability floor (no IDs, no feed, no cheap hash). If the schema survives both extremes, it survives everything between. Building against Dropbox alone would silently bake in "stable IDs always exist."

### Sensitivity

Investor documents are confidential. Derived artifacts (summaries, extracted text, embeddings) are **as sensitive as the originals** — they live inside the same trust boundary, encrypted at rest, never leaving the deployment. This is a launch requirement, not a hardening task.

## 6. Reference stack

| Layer | Technology |
|---|---|
| Connectors / sync | Python, provider SDKs / WebDAV |
| Queue | Redis + Celery |
| Extraction | Docling (primary), Apache Tika (fallback), local OCR, Whisper |
| Intelligence | Local LLM via Ollama |
| Catalogue + search | PostgreSQL (metadata, FTS, pgvector) — no separate vector DB until proven necessary |
| Derived artifact cache | MinIO |
| API | FastAPI → OpenAPI tool server + MCP |
| Chat UI | Open WebUI (add-on, not core) |

## 7. Roadmap

**M1 — Sync core (the real product).**
Dropbox connector → event schema → identity engine → canonical registry. Local-folder connector as the abstraction guardrail. Extraction + short summaries.
*Exit test:* upload → indexed · rename/move → intelligence retained · edit → new version, reprocessed · delete → tombstone · restore → history intact · duplicate → processing reused.

**M2 — Intelligence.** Detailed summaries, controlled taxonomy, entities, dates, section chunking, FTS + pgvector, Document Cards.

**M3 — Retrieval + surface.** FastAPI search service, hybrid two-level retrieval, PageIndex per document, reranking, Open WebUI integration, cited answers.

**M4 — Breadth.** Nextcloud/OpenCloud (WebDAV), SharePoint, folder/topic summaries, related-document + duplicate detection, virtual topic pages.

**Don't start with Open WebUI. Don't start with PageIndex. Don't start with vectors.** Once M1's semantics are solid, those genuinely become plugins.

## 8. Glossary

| Term | Meaning |
|---|---|
| **Source / Provider** | An external storage system (Dropbox, SharePoint, SFTP…). Always the system of record. |
| **Connector** | Layer-1 plugin translating one provider into the unified event schema. |
| **Raw source event** | Connector output: `SourceObjectDiscovered/Modified/Moved/Deleted/Restored`. |
| **Identity engine** | Resolves raw events into canonical document events using registry history. |
| **Canonical registry** | The document/location/version tables; the platform's spine. |
| **Document** | The durable identity (`document_id`), independent of path, name, provider. |
| **Content Object** | Unique content (by hash); the unit processing attaches to. |
| **Derived artifact** | Any processor output: extracted text, summary, PageIndex tree, embeddings. Disposable, regenerable, cached. |
| **Document Card** | The human-readable intelligence page for one document. |
| **Tombstone** | A deleted document's retained record and intelligence. |
| **Capability tier** | What a provider offers (stable ID / change feed / cheap hash); drives identity strategy. |
