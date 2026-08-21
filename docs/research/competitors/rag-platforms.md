# Competitor sweep: modern open-source RAG / knowledge platforms

Question: **does any of them solve durable, source-independent file identity?**

Method: every repo was shallow-cloned and read locally (not from memory, not from
marketing pages). Repo metrics via the GitHub API on 2026-08-21. Every claim below
carries a file path, symbol name, or issue URL.

Screening question applied first to each product:

> Does it do incremental sync with external storage providers at all, or is it
> upload / one-shot-ingest only?

A product that only accepts pushed uploads cannot solve our problem — there is no
"source" whose renames it could survive — so it is dismissed in two sentences.

---
