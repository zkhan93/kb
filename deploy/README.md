# Deploying kb + MedVault on the NAS

CI builds two images on every push to `main`. Each is pushed only after its own tests pass:

| Image | Built from | Port |
|---|---|---|
| `ghcr.io/zkhan93/kb` | repo root (`Dockerfile`) | 8000 |
| `ghcr.io/zkhan93/medvault` | `apps/medvault/` | 8090 → 3000 |

The images are tagged `latest` (main), `sha-<commit>`, and `1.2.3` / `1.2` when you push a tag `v1.2.3`.
They are built for `linux/amd64`, which covers the Intel N150.

## First install

On the NAS, in a folder of its own, e.g. `/srv/kb`:

```bash
curl -fsSLO https://raw.githubusercontent.com/zkhan93/kb/main/deploy/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/zkhan93/kb/main/deploy/.env.example -o .env
chmod 600 .env
```

(Or copy the two files over with `scp`. You don't need the rest of the repo on the NAS.)

1. Create the data folders. kb runs as uid 10001, so it must own its folders:
   `mkdir -p data/kb data/kb-secrets data/postgres && sudo chown 10001:10001 data/kb data/kb-secrets`
2. Fill in `.env`. Generate each secret with `openssl rand -hex 32`:
   `KB_API_TOKEN`, `JWT_SECRET`, `POSTGRES_PASSWORD`, `MCP_TOKEN`. Choose `APP_PASSWORD` yourself.
   Add `ANTHROPIC_API_KEY` and the storage app password.
3. If the repo is private, its images are private too. Log in once with a GitHub token
   (classic, scope `read:packages` only):
   `echo <token> | docker login ghcr.io -u zkhan93 --password-stdin`
4. Start kb first: `docker compose up -d kb`.
5. Open `http://<nas>:8000` and paste `KB_API_TOKEN`. Add the OpenCloud/Nextcloud source (type its
   app password there; kb stores it encrypted), and choose the folders to watch.
6. Give MedVault its read-only token:
   `docker compose exec kb kb app add medvault --grant <source_id>:/Medical`.
   Put the printed `kbapp_…` value in `.env` as `KB_TOKEN`.
7. `docker compose up -d`, then open `http://<nas>:8090`.

## Updating

```bash
docker compose pull && docker compose up -d
```

To pin a version, set `KB_TAG` / `MEDVAULT_TAG` in `.env` to a `sha-…` or release tag.
To go back, set the tag to the previous one.

## Backups

Everything is under `DATA_DIR` (default `./data`):

- `kb/`: kb's database and extraction cache
- `kb-secrets/kb.key`: the key that encrypts stored source credentials
- `postgres/`: MedVault's database

Without `kb.key`, kb's stored credentials can't be read. Back it up separately from the rest.
Your documents themselves stay in OpenCloud/Nextcloud: neither app ever writes there.

## What never goes in git

`.env`, `data/`, any `*.db`, `*.key` or token file. Two things guard this:

- `.github/workflows/secrets.yml` scans every push and PR with gitleaks, across the full history.
- `.githooks/pre-commit` refuses such files and scans staged changes. Enable it once per
  clone: `git config core.hooksPath .githooks`.

CI itself needs no secrets: it pushes images with the built-in `GITHUB_TOKEN`.
