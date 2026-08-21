# PyPI near-matches — shortlist (deep dive queued)

Found by direct PyPI search (relevance-sorted). These would not appear in any
"best of" listicle, which makes them the highest-value prior art to check:
small packages positioned almost exactly like us.

| Package | Last release | Blurb (verbatim) | Why it matters |
|---|---|---|---|
| **agentf** | Apr 2026 | "Self-hosted AI knowledge platform with 27 data source connectors, hybrid search, and MCP server" | **Closest positioning match to our thesis.** The "27 connectors" claim needs verifying against code. |
| **kbforge** | ~12h ago | "Agent-first knowledge bases, forged from your systems of record" | Actively developed *right now*; "systems of record" is our exact framing |
| **mnemosyne-connectors** | Jun 2026 | "Sync external data sources… incremental sync, content deduplication, per-source chunking strategies" | Claims both incremental sync **and** content dedup — the two halves of our core |
| **ingestlib** | Jul 2026 | "Self-hosted document intelligence for RAG — parse, classify, split, extract… MCP server" | Our Layer 3 as a package; possible component |
| **muleline** | Mar 2026 | "Universal file sync engine. Chunked resumable uploads, SHA-256 dedup, storage backend connectors" | Sync engine + hash dedup; likely upload-oriented |
| **bizon** | Aug 2026 | "Extract and load your data reliably from API Clients with native fault-tolerant and checkpointing mechanism" | Checkpointing/cursor model worth comparing |
| **infona-client** | recent | "Infona living context graph (OSS core)" | Unknown; needs triage |
| **neumai** | Jan 2024 | "Package containing connectors for Neum AI" | Likely dead — worth knowing *why* the company stopped |

## Negative results (evidence too)

- `"durable identity" OR "file identity" OR tombstone rename move document registry`
  → **0 results.** PyPI's search doesn't honour OR syntax, so this is weak
  evidence, but no package self-describes with this vocabulary.
- Storage-abstraction packages (`msaFilesystem`, `genro-storage`,
  `semos-agentura-files`, the `django-*-webdav-storage` family) are all
  **fsspec-style filesystem abstraction** — path in, bytes out. None track
  identity, change, or history. This is the category people build instead of
  ours, and it is not the same thing.

## Screening questions for the deep dive

1. Real project or thin/abandoned/overclaiming? (public repo, LOC, tests,
   download counts, README-vs-code)
2. Incremental sync from external providers, or upload/one-shot only?
3. Then the standard rubric: rename / move / folder-rename / delete→restore /
   duplicate tests; cursor persistence; history; artifact caching.
