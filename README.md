# kb — federated document intelligence

Connect to any storage provider, maintain a durable source-independent identity
for every document, and enrich them with local AI — without ever touching the
originals.

See [VISION.md](VISION.md) for the full design rationale. **The core product is
not RAG**; it is a durable file-intelligence indexer. Vector search, PageIndex,
and chat are add-ons that plug into it.

## Status — M1 core, working

The founding rule holds end to end:

> A file's identity must be independent of its current path, filename, or provider.

Verified at both capability extremes (14 tests, `pytest`):

| Exit criterion | Behaviour |
|---|---|
| upload | indexed, processors run |
| rename | same `document_id`, zero reprocessing, artifacts retained |
| move | same `document_id`, location history appended |
| edit | new version, processors re-run |
| delete | tombstone; history and intelligence retained |
| restore | same `document_id` reactivated, history intact |
| duplicate | processing reused (including across providers) |

## Layout

```
src/kb/
  events.py              unified vocabulary: capabilities, observations, canonical events
  connectors/
    base.py              the six-method connector contract
    local_folder.py      tier 3 capability floor (no ids, no feed, no free hash)
  identity.py            the identity engine — raw observations -> canonical events
  registry/
    models.py            documents / locations / versions / content_objects / artifacts
    store.py             registry data access
  processing.py          processor plugin DAG, cached by content hash
  sync.py                orchestrator
  cli.py
```

## Try it

```bash
uv venv && uv pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

Drive a real directory tree:

```bash
.venv/bin/python -m kb.cli sync ~/Documents --source-id docs
.venv/bin/python -m kb.cli ls
.venv/bin/python -m kb.cli show <document-id-prefix>
```

Rename, move, or edit files and sync again — identity survives.

## Adding a provider

Implement six methods and declare capabilities:

```python
class MyConnector:
    kind = "myprovider"

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(stable_object_id=True, change_feed=True,
                            hash_without_download=True, permissions=True)

    def list_changes(self, cursor): ...
    def get_object(self, object_id): ...
    def get_content(self, object_id): ...
    def get_metadata(self, object_id): ...
    def get_permissions(self, object_id): ...
    def resolve_path(self, object_id): ...
```

Nothing downstream is provider-aware. The declared capabilities pick the
identity engine's resolution strategy: lookup when stable ids exist, hash-based
pairing when they do not.

## Next

- Dropbox connector (tier 1; the primary corpus)
- SharePoint / Graph connector
- Real extraction (Docling, Tika, OCR) and LLM enrichment behind the existing
  processor interface
- Postgres + FTS + pgvector; two-level retrieval; FastAPI + MCP surface
