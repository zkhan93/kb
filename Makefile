# kb — one entry point for the three deliverables: core, api, web.
#
# The two halves of the running system are separate processes on purpose (see
# docs/architecture.md §4.8), which is exactly why they need one command to
# start them together. `make dev` is that command.
#
# Every recipe is a single shell command: macOS ships GNU Make 3.81, which
# ignores .ONESHELL silently, so a multi-line recipe would run each line in its
# own shell and `trap` / `&` / `wait` would quietly do nothing.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

PY        := .venv/bin/python
API_PORT  ?= 8000
WEB_PORT  ?= 5173

# Left empty on purpose. Setting it here would override KB_DATABASE_URL from a
# .env, and an override you did not write is the worst kind. Pass DB=... to win
# over both; otherwise .env decides, then the built-in sqlite:///kb.db.
DB        ?=
DB_ENV    := $(if $(DB),KB_DATABASE_URL="sqlite:///$(DB)",)
DB_FLAG   := $(if $(DB),--db "sqlite:///$(DB)",)

# Vite needs Node 20.19+. An older `node` first on PATH is the normal case when
# nvm is installed, so resolve the version in .nvmrc rather than letting every
# target fail with a crypto error from deep inside Vite.
NVMRC := $(shell cat .nvmrc 2>/dev/null)
NODE  := $(shell \
  if [ -n "$$(command -v node 2>/dev/null)" ] && \
     [ "$$(node -p 'process.versions.node.split(\".\")[0]' 2>/dev/null || echo 0)" -ge 20 ]; then \
    command -v node; \
  elif [ -x "$$HOME/.nvm/versions/node/v$(NVMRC)/bin/node" ]; then \
    echo "$$HOME/.nvm/versions/node/v$(NVMRC)/bin/node"; \
  fi)
NODE_BIN := $(patsubst %/,%,$(dir $(NODE)))
NPM      := PATH="$(NODE_BIN):$$PATH" npm

.PHONY: help dev serve install build check test demo clean node

help:
	@printf '%s\n' \
	  'kb — federated document intelligence' \
	  '' \
	  '  make dev        API on :$(API_PORT) and the UI on :$(WEB_PORT), together (Ctrl-C stops both)' \
	  '  make serve      build the UI, then serve everything from one process' \
	  '  make install    Python dev install + npm install' \
	  '  make build      build the UI into web/dist' \
	  '  make test       pytest + svelte-check' \
	  '  make demo       populate the database with a realistic history to look at' \
	  '  make clean      remove build output and caches' \
	  '' \
	  '  Config comes from .env (see .env.example); the shell wins over it.' \
	  '  Override: API_PORT=8080 WEB_PORT=3000 DB=/tmp/kb.db make dev'

# -- the combined dev loop ----------------------------------------------------
#
# `kill 0` signals the whole process group, so neither half is left holding a
# port after the other dies — the failure mode that makes people stop trusting
# a combined dev command and go back to two terminals.

dev: node web/node_modules
	@trap 'kill 0' EXIT INT TERM; \
	printf 'api  \342\206\222 http://127.0.0.1:%s   (reloads on save)\n' '$(API_PORT)'; \
	printf 'web  \342\206\222 http://127.0.0.1:%s   \342\206\220 open this one\n\n' '$(WEB_PORT)'; \
	$(DB_ENV) $(PY) -m uvicorn kb.api.app:app_from_env \
	  --factory --host 127.0.0.1 --port $(API_PORT) --reload --reload-dir src & \
	KB_API="http://127.0.0.1:$(API_PORT)" $(NODE) web/node_modules/vite/bin/vite.js \
	  web --port $(WEB_PORT) --strictPort & \
	wait

# -- production shape: one process, built assets ------------------------------

serve: build
	@$(PY) -m kb.cli $(DB_FLAG) serve --port $(API_PORT)

# -- setup, build, test -------------------------------------------------------

install: $(PY) node
	@$(PY) -m pip install -q -e ".[dev,api,webdav,ai]" && \
	$(NPM) --prefix web install --no-audit --no-fund

$(PY):
	@python3 -m venv .venv && $(PY) -m pip install -q --upgrade pip

web/node_modules: web/package.json node
	@$(NPM) --prefix web install --no-audit --no-fund && touch web/node_modules

build: node web/node_modules
	@$(NPM) --prefix web run build

check: node web/node_modules
	@$(NPM) --prefix web run check

test:
	@$(PY) -m pytest -q && $(MAKE) --no-print-directory check

demo:
	@$(PY) -m kb.cli $(DB_FLAG) demo /tmp/kb-demo

clean:
	@rm -rf web/dist src/kb/api/web_dist .pytest_cache .vite && \
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +

# -- guard --------------------------------------------------------------------

node:
ifeq ($(strip $(NODE)),)
	@printf '%s\n' \
	  'No Node 20.19+ found.' \
	  '  .nvmrc asks for v$(NVMRC) — install it with:  nvm install $(NVMRC)' \
	  '  Or put a recent node first on PATH.' >&2; exit 1
endif
