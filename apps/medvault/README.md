# MedVault

A self-hosted family health record built on **kb**, the shared file-intelligence core (`~/repos/knowledge`), which watches the file storage you already run (OpenCloud, Nextcloud, or any WebDAV server).

**Your storage owns the files.** You keep and organise medical reports in OpenCloud or Nextcloud however you like. kb connects to the storage; MedVault never does. For each person, you pick the folders that hold their records, for example `Family/Ammi/Medical`. MedVault then:

1. Follows those folders, including sub-folders, through kb's change feed, and **only reads**. Nothing moves, renames, deletes or writes a file: kb's API offers only reads.
2. Has kb read each PDF or photo with AI (Claude, or a local model through Ollama) and pull out lab results, medications, diagnoses, allergies and vaccinations. Each person gets a kb extraction profile: MedVault's schema and prompt, the model that person chose, and their folders. MedVault itself never calls an AI.
3. Shows that person's record: a one-page summary to show a doctor, lab trend charts, and a document timeline.
4. Offers the same organised data to AI agents over **MCP**.

Every extracted value links back to the page of the original it came from. Documents stay marked **to review** until someone has checked the values against the original.

When you reorganise files in storage, MedVault follows. A rename, move or copy is recognised by content and reuses the existing extraction, so the AI doesn't run again. An edited file is read again. A deleted file is shown as **file gone**, and its values are kept.

Changing a person's AI model doesn't silently re-run anything (that costs money). Their documents are marked **older reading** and keep their values, and the person page offers **Re-extract**. A re-read that fails keeps the last good values and shows the error.

The database is an index of what was read from your files. If you lose it, MedVault rebuilds it by reading the folders again; only your manual corrections would be lost.

## For AI agents (MCP)

Set `MCP_TOKEN` and point an MCP client at `http://<host>:8090/api/mcp` (Streamable HTTP) with `Authorization: Bearer <MCP_TOKEN>`. Tools:

| Tool | Returns |
|---|---|
| `list_people` | everyone MedVault keeps records for |
| `get_health_summary` | current medications, conditions, allergies, immunizations, latest labs |
| `get_lab_history` | every result of one test over time |
| `list_documents` | documents by type or keyword |
| `get_document` | one document with everything extracted from it, by page |

Results link back to the document in MedVault (set `PUBLIC_URL`), and say which values a person hasn't checked yet. Raw file content (full text, pages) is meant to come from the shared core (kb) rather than from this app.

```bash
claude mcp add --transport http medvault http://192.168.1.103:8090/api/mcp --header "Authorization: Bearer $MCP_TOKEN"
```

## Run it

```bash
kb app add medvault --grant <source>:/Medical    # in kb: prints MedVault's token once
cp .env.example .env    # passwords, KB_URL + KB_TOKEN, AI key
docker compose up -d    # http://<host>:8090
```

Run kb first and connect your storage there (kb's UI or `kb source add`). MedVault can only see the folders its kb token grants. The stack is two containers: MedVault (API and web UI) and Postgres. kb does the file work and the AI, so kb needs the AI credentials (`ANTHROPIC_API_KEY`, or `KB_OLLAMA_URL` for local models), not MedVault.

**AI provider.** `AI_PROVIDER` is the default for new people; each person can pick another under Settings.
- `claude` gives the best accuracy on messy scans and handwriting. kb sends documents to the Anthropic API.
- `ollama` keeps everything on your network. kb needs a vision model in its Ollama (`ollama pull qwen2.5vl:7b`). It is weaker on poor scans.
- `mock` returns minimal fake data from kb, for development only.

## Develop

```bash
docker compose -f docker-compose.dev.yml up -d   # Postgres and a WebDAV server on :58080 (user dev/dev)
# kb against that WebDAV server: see knowledge/README.md; grant MedVault nextcloud:/Medical
cd api && npm install && npm run start:dev       # API on :3000, reads api/.env
cd web && npm install && npm run dev             # UI on :5173, proxies /api to :3000
```

Example `api/.env` for development:

```
DATABASE_URL=postgres://medvault:medvault@localhost:55432/medvault
KB_URL=http://localhost:8000
KB_TOKEN=kbapp_...
AI_PROVIDER=mock
APP_PASSWORD=devpassword
JWT_SECRET=dev-only-secret-change-me-0123456789abcdef
```

- **API:** NestJS 12, Drizzle ORM on Postgres.
- **UI:** Vue 3 + Vite + Chart.js.
- **Tests:** `cd api && npm test`.

## Security notes

- There is one household password. Run MedVault on your LAN or behind a VPN (Tailscale, WireGuard), not on the open internet.
- Postgres holds the extracted values in plain form. Put the volume on an encrypted disk and back it up together with your storage.
- Document text is treated as data in the AI prompt, but the AI can still misread values. That is why the review step exists.

## Credits

The data model follows the FHIR resources used by [Fasten Health](https://github.com/fastenhealth/fasten-onprem) (Observation, MedicationStatement, Condition, AllergyIntolerance, Immunization, DocumentReference). No Fasten code is included.

## Tests

```bash
cd api
npm test                 # unit tests
npm run typecheck && npm run lint
# end to end: the real API + a real Postgres + a fake kb (test/fake-kb.ts)
docker run -d --rm --name medvault-e2e-pg -p 55433:5432 -e POSTGRES_PASSWORD=test postgres:17-alpine
TEST_DATABASE_URL=postgres://postgres:test@localhost:55433/postgres npm run test:e2e
```

CI (`.github/workflows/medvault.yml`) runs all of these, plus the web build, before it builds the image.
Deploying on a NAS: see [`deploy/README.md`](../../deploy/README.md).
