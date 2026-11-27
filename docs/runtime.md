# Runtime: one container, a few processes

> **Status (Nov 2026):** accurate for today's code (SQLite, one process
> group). The agreed direction moves state and the queue to Postgres — see
> [core-design.md](core-design.md) §4 and §10.

The whole system runs from one image with one command:

```bash
kb up
```

That starts a process group — surfaces, workers, a scheduler — against one
SQLite file and one artifacts directory. No Postgres, no Redis, no MinIO, no
message broker. This document explains the shape and why it is drawn this way.

---

## The process group

```
┌──────────────────────── one container ────────────────────────┐
│  kb up  (supervisor, PID 1)                                     │
│                                                                │
│   ├─ surfaces   uvicorn ─┬─ /mcp    the product surface        │
│   │  (one process)       ├─ /api    the inspector (not it)     │
│   │                      └─ /       the web page               │
│   │                                                            │
│   ├─ worker-0   claim a job → run the processor DAG → ack      │
│   ├─ worker-1   (as many as --workers)                         │
│   └─ scheduler  enqueue due scans, deduplicated                │
└────────────────────────────────────────────────────────────────┘
         │                                    │
   sqlite:///kb.db (WAL)              artifacts/ (filesystem
   registry · history · jobs          or MinIO — pluggable)
```

**Why the surfaces are one process and the workers are not.** MCP, the REST
inspector, and the web page are async request handlers — they share one event
loop happily. Extraction and embedding are CPU/GPU-bound; run them on that loop
and every request stalls behind a PDF. So the surfaces collapse into one uvicorn
process and the file-crunching runs beside it as separate worker processes.
That single distinction is the entire reason for "multiple processes."

**Why the supervisor dies when a child dies.** `kb up` is a process launcher,
not a service mesh. If a worker crashes, it takes the whole group down so the
orchestrator restarts a clean container — better than a box limping with a dead
worker nobody noticed. It forwards SIGTERM/SIGINT so a `docker stop` is a
graceful drain, not a kill. See [`supervisor.py`](../src/kb/supervisor.py).

Run the pieces separately if you ever want to — `python -m kb.jobs.worker`,
`python -m kb.jobs.scheduler`, `uvicorn kb.api.app:app_from_env --factory` — but
one box needs one command.

---

## The queue, in SQLite

The background system is a `jobs` table in the same database, claimed with the
one primitive SQLite gives us for the job:

```sql
UPDATE jobs SET status='running', claimed_by=?, attempts=attempts+1
WHERE id = (SELECT id FROM jobs
            WHERE status='queued' AND run_after <= now
            ORDER BY priority DESC, run_after, created_at
            LIMIT 1)
RETURNING id;
```

Atomic under SQLite's one-writer rule: two workers cannot claim the same row,
because the second's write blocks on the first and then sees the status changed.
[`queue.py`](../src/kb/jobs/queue.py) builds enqueue / claim / ack / fail / reap
on top of it. What each part buys:

| Property | How | Why it matters |
|---|---|---|
| durable | rows in SQLite, WAL mode | a restart resumes; sync state is never in memory only |
| at-least-once | ack only after the handler returns | a worker can die mid-job and the job runs again — handlers are idempotent |
| retries | `fail` requeues with exponential backoff, caps at `max_attempts`, then parks as FAILED | a flaky source recovers on its own; a broken one stops and is visible |
| no pile-up | `dedup_key` (unique) | the scheduler enqueuing `scan:nc` every 15s while a scan takes 5 min enqueues once |
| crash recovery | `reap_stale` returns a dead worker's RUNNING job after a visibility timeout | a killed worker loses no work |
| fairness | ordered by priority then age | a user-triggered scan jumps the periodic ones |

**The ceiling, stated plainly:** one writer, one machine. This is a single-node
design — the accepted bound of the SQLite deployment. Workers scale as processes
on the box, not across boxes. Lifting it is a database-URL change to Postgres,
not a rewrite, because everything above speaks SQLAlchemy and the claim maps
straight onto `FOR UPDATE SKIP LOCKED`.

WAL, `busy_timeout`, `synchronous=NORMAL`, and `foreign_keys=ON` are set on every
connection ([`registry/store.py`](../src/kb/registry/store.py)) — without them the
one file could not be shared by several processes at all.

---

## Two ways a scan starts

- **Automatically** — the scheduler enqueues a `scan` for each source whose
  `refresh_seconds` has elapsed. This is the background path, and the workers
  crunch it.
- **On demand, synchronously** — `POST /api/sources/{id}/sync` runs one pass
  inline and returns the report. This is the "run it now and tell me what
  happened" affordance; it deliberately does not go through the queue, because
  its whole value is immediate feedback.

Both call the same `SyncService`. The queue is for unattended cadence; the inline
endpoint is for a human watching.

---

## Storage: derived only, never the originals

The bytes never move. SQLite holds identity, history, and the queue; the
artifacts directory holds only what we *derive* — extracted text, page maps,
thumbnails. Content-addressed, so the path falls straight out of the cache key:
`artifacts/{content_hash}/{processor}@{version}.json`. Filesystem by default;
MinIO is a pluggable backend for a deployment that wants object storage, not a
requirement.

The original file is fetched from the source, streamed, and forgotten. A
processor upgrade therefore costs a re-download — the deliberate trade for
having no data gravity and no copy of a confidential corpus to secure.

---

## Inspecting it

```bash
kb up            # everything
kb jobs          # queue: queued / running / done / failed, and recent history
kb ls            # documents crunched
kb scan <id>     # one pass now, synchronously (bypasses the queue)
```

`kb jobs` reads the same table the workers claim from, so it is an honest view of
what the background system is doing right now.
