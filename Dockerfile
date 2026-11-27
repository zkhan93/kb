# kb: the file-intelligence service, as one container running `kb up`
# (API + UI, workers, scheduler).
#
# State lives in two volumes, kept apart on purpose:
#   /data     the registry database and the encrypted secret store
#   /secrets  the key that decrypts the secret store
# A backup or copy of /data alone yields no storage passwords. kb refuses a
# key file inside the data directory, so do not point both at one volume.
#
# Build:  docker build -t kb .
# Run:    docker run -p 8000:8000 -e KB_API_TOKEN=... \
#           -v kb-data:/data -v kb-secrets:/secrets kb

# -- the UI -------------------------------------------------------------------
FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# -- kb -----------------------------------------------------------------------
FROM python:3.12-slim

# poppler-utils: pdftoppm, which the local (Ollama) provider uses to turn PDF
# pages into images. Claude reads PDFs directly and does not need it.
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY pyproject.toml README.md ./
COPY src/ src/
# The built UI ships inside the package (see [tool.hatch.build] artifacts).
COPY --from=web /web/dist/ src/kb/api/web_dist/
RUN pip install --no-cache-dir ".[api,webdav,ai]" \
 && rm -rf /src

RUN useradd --system --uid 10001 --home-dir /data kb \
 && mkdir -p /data /secrets \
 && chown kb:kb /data /secrets \
 && chmod 700 /data /secrets
USER kb
WORKDIR /data

ENV KB_DATA_DIR=/data \
    KB_DATABASE_URL=sqlite:////data/kb.db \
    KB_SECRET_KEY_FILE=/secrets/kb.key \
    PYTHONUNBUFFERED=1

VOLUME ["/data", "/secrets"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"]

# Refuses to start without KB_API_TOKEN: it binds a routable interface.
CMD ["kb", "up", "--host", "0.0.0.0", "--port", "8000"]
