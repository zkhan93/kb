# Ecosystem sweep: who has already built this?

Search date: 2026-08-21. Written incrementally as the sweep ran.

**What we are looking for.** Anything that already does the four things our
design does together: (1) read-only connectors to Dropbox / SharePoint /
Nextcloud-WebDAV / SFTP / S3, (2) a durable per-document identity independent of
path and filename, (3) incremental change detection with per-provider cursors
covering renames, moves, edits, deletes and restores, (4) derived AI artifacts
cached by content hash so a rename is free and a duplicate is processed once.

Finding prior art is the *goal*, not the risk.

Scoring shorthand used throughout:

| Column | Meaning |
|---|---|
| **ID** | durable identity across rename/move — yes / partial / no / unknown |
| **CUR** | incremental sync from external providers with cursors |
| **CAS** | caches derived work keyed by content hash |

`partial` is used strictly: it means the mechanism exists but is defeated by
some common case (e.g. identity survives rename but not a move across a share
boundary; or dedup exists for storage but not for derived work).

