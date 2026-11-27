# Vision

> **kb reads your files so your apps don't have to.**
> It watches the storage you already self-host, keeps track of every file
> through renames, moves and edits, and produces the facts in those files —
> text, pages, summaries, entities, dates, domain extractions, search — once,
> with provenance, for any app that needs them.

Think of paperless-ngx with paperless-ai bolted on, minus the filing cabinet:
kb is the brain, not the cabinet. The files stay in Nextcloud (and later
OpenCloud). kb keeps only the results, in the shape the apps need.

---

## 1. Three things, three owners

| | Owns | Does not |
|---|---|---|
| **Storage** — Nextcloud, OpenCloud | the files themselves, arranged by the user; the system of record for bytes | anything intelligent |
| **kb** | *understanding files*: the storage credentials and which paths to watch (set in kb's own UI), each file's identity across renames, moves and edits, its content (text layer, OCR, page images), AI extraction, the provenance of every result, and streaming originals to apps | know what a lab result or a passport *means*; write anything to storage |
| **Apps** — MedVault, the identity/career app, … | *meaning*: the domain model, what a folder means (`Medical/Ammi/` is Ammi), cross-file conclusions, user corrections and verified values, their own UI and login | touch storage, hold its credentials, parse files, or run AI over a file's bytes |

kb stands on its own — point it at your storage and it is useful with no app.
Apps depend on kb and cannot run without it: they read documents, results and
originals through kb's API, with a token limited to the paths they may see.

**Nothing writes.** The user organises files in Nextcloud or OpenCloud. kb and
every app are read-only; an app may treat folders as hints, never rearrange
them.

**Two MCP layers.** kb's MCP serves raw content — documents, text, pages,
search — to agents. Each app's MCP serves its organised domain data (MedVault:
people, medications, labs), linked back to kb documents.

### The line between kb and an app

> **If the AI has to open the file, it is a kb job.
> If it reasons over facts kb already produced, it is the app's job.**

Apps may use their own LLMs — to decide that two scans are one passport, that
"ACME Ltd" and "ACME Limited" are one employer, or that there is a gap in an
employment history. They do it over kb's results, and they keep the `run_id`s
their conclusions rest on, so every conclusion traces back to a page of a file.

Holding this line is what keeps every expensive read of a file cached,
versioned and attributable, and stops an app quietly re-reading the same
passport scan with a different model.

---

## 2. What kb produces

Two layers, with different owners and different sharing:

| **Shared layer** — computed once per file content, used by every app | **App layer** — per app, from the app's own schema |
|---|---|
| text layer, or OCR for scans and photos | domain tags (`lab_report`, `degree_certificate`, …) |
| page images (and image normalisation for phone photos) | domain extractions (lab values; a passport's number and expiry) |
| table of contents | |
| short and detailed summary | |
| document-type classification | |
| entities and dates | |
| embeddings, full-text and vector search | |

An app declares what it wants as an **extraction profile** — a JSON Schema, a
prompt, which files it applies to, and which models may run it. kb runs it and
tells the app when results are ready. See
[docs/core-design.md](docs/core-design.md).

---

## 3. Why kb tracks identity

kb gives every file a durable `document_id` that does not change when the file
is renamed, moved or edited. Two reasons:

1. **AI cost is paid once per content, not per path.** Results are keyed by the
   file's content, so a move, a rename, or the same PDF uploaded twice costs
   nothing. The user reorganising folders must not trigger a second
   extraction. The same report in two family members' folders is two documents
   but one extraction. Apps never know: they ask for each document's result,
   and kb answers from what it already read.
2. **Apps need a reference that survives.** A MedVault lab value points at the
   kb document it came from; that pointer must not break when the user moves
   the PDF into another folder.

Deleted files are tombstoned, and **their results are kept for 30 days**. A file
deleted by mistake and put back within that window — at any path — gets its
results back without another AI call. After 30 days with nothing referencing
them, results are purged.

---

## 4. Design rules

Carried over from the first version of kb, because they held up:

1. **Identity is independent of path, name and provider.** Everything hangs off
   `document_id`, never a filename.
2. **"The file moved" is not "the bytes changed".** Only new content can cause
   AI work. Renames and moves are bookkeeping.
3. **Results are keyed by content plus everything that produced them** — model,
   prompt and schema version, and the upstream results they read. Change any of
   those and it is a new result; change none and it is a cache hit.
4. **Absence is not evidence.** An empty or failed listing never tombstones
   anything.
5. **Read-only toward storage, everywhere.** kb never writes, moves or deletes
   a file, and apps never reach storage at all. The user arranges files; kb
   observes, and its identity engine recognises a move as the same document.

New, from building MedVault:

6. **Only kb holds storage credentials, encrypted, with the key elsewhere.** A
   Nextcloud app password cannot be made read-only, so a copied database or
   backup must not yield one. Apps hold kb tokens scoped to sources and paths;
   kb answers every request, search included, only from inside those grants.
   Work is shared underneath; access never is.
7. **AI results are not disposable.** A text extraction is cheap to redo; an LLM
   extraction costs money and does not come back identical. Runs are kept, with
   the model that actually answered, and are never silently overwritten.
8. **Corrections belong to the app.** kb holds what the AI said; the app holds
   what a person verified. A new run can never erase a correction.
9. **kb does its own extraction.** Storage-side text extraction (OpenCloud's
   Tika search, Nextcloud full-text search) feeds the server's own search index
   and is not served to other apps in a usable form. kb uses storage only for
   what it does reliably: file id, etag, size, type, checksum.

---

## 5. Not kb's job

- **Storage.** kb holds no originals and never writes to the source; it
  streams originals from storage when an app asks.
- **Domain schemas and rules.** No medical, identity or career concepts in kb.
- **Domain UI.** kb's UI is for setting up sources and watched paths and
  seeing what kb knows; the organised, domain-specific views are the apps'.
- **Chat.** Search is in scope; a chat interface is an app.

---

## 6. Stack

- **kb: Python.** The document tooling (Docling, PyMuPDF, OCRmyPDF/Tesseract,
  sentence-transformers) lives there, and so do kb's tested identity engine and
  WebDAV connector. Postgres for state, pgvector for search, a Postgres-backed
  job queue.
- **Apps: TypeScript** (NestJS, Vue), as MedVault is.
- **Between them: HTTP**, described by OpenAPI, with a generated TypeScript
  client. Apps never import kb code — the language gap enforces the boundary.

---

## 7. Consumers

| App | Uses kb for |
|---|---|
| **MedVault** — family medical records | reading lab reports, prescriptions and discharge summaries into labs, medications and conditions, each linked to its page |
| **Identity / education / career app** (next) | reading passports, IDs, certificates, transcripts, offer letters and payslips into a personal record |

---

## 8. Glossary

| Term | Meaning |
|---|---|
| **Source** | a storage account and path kb watches, set up in kb's UI, e.g. one Nextcloud user's `/Medical` |
| **App token** | what an app holds instead of storage credentials: access to named sources and paths only |
| **Document** | a file's durable identity (`document_id`), independent of path and name |
| **Version** | one content of a document; a new version exists only when the bytes change |
| **Content object** | unique bytes, by hash; what results attach to |
| **Shared layer** | results every app can use: text, pages, summary, entities, search |
| **Extraction profile** | an app's declared schema + prompt + scope + model policy |
| **Extraction run** | one execution of a profile on one content, with full provenance |
| **Tombstone** | a deleted document's retained record; its results live 30 more days |
