SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PYTHON := $(ROOT)/backend/.venv/bin/python
.DEFAULT_GOAL := help

.PHONY: help setup setup-baseline setup-improved data migrate seed-policies dev dev-check test test-backend test-frontend test-e2e build generate-api-types models-provision models-verify models-status models-serve

help:
	@printf '%s\n' 'setup / setup-baseline   Sync locked baseline Python + frontend dependencies' 'setup-improved          Sync locked improved CPU dependencies + frontend' 'data                    Create or verify frozen smoke and benchmark fixtures' 'migrate / seed-policies  Initialize local DB / explicitly seed synthetic policies' 'dev / dev-check         Start API, Next and one worker / preflight only' 'test                    Backend tests + frontend tests, lint and typecheck' 'test-backend / test-frontend / build' 'test-e2e                Browser workflow tests against the running local app' 'generate-api-types      Generate frontend types from current backend OpenAPI' 'models-provision        Explicit network downloads of pinned local assets' 'models-serve            Serve pinned local Ollama in foreground, no cloud' 'models-verify           Run real inference and write verification marker' 'models-status           Inspect assets and marker without inference'

setup: setup-baseline

setup-baseline:
	cd "$(ROOT)/backend" && uv sync --locked --python 3.12
	cd "$(ROOT)/frontend" && npm ci

setup-improved:
	cd "$(ROOT)/backend" && uv sync --locked --python 3.12 --extra improved
	cd "$(ROOT)/frontend" && npm ci

data:
	"$(PYTHON)" "$(ROOT)/scripts/generate_dataset.py" --count 10 --seed 731 --output "$(ROOT)/data"
	"$(PYTHON)" "$(ROOT)/scripts/generate_dataset.py" --count 100 --seed 731 --output "$(ROOT)/data/benchmark-v1"

migrate:
	cd "$(ROOT)/backend" && "$(PYTHON)" -m app.cli init-db

seed-policies: migrate
	cd "$(ROOT)/backend" && "$(PYTHON)" -m app.retrieval.service "$(ROOT)/data/synthetic_policies"

dev:
	"$(PYTHON)" "$(ROOT)/scripts/dev.py"

dev-check:
	"$(PYTHON)" "$(ROOT)/scripts/dev.py" --check

test: test-backend test-frontend

test-backend:
	cd "$(ROOT)/backend" && "$(PYTHON)" -m pytest

test-frontend:
	cd "$(ROOT)/frontend" && node --experimental-strip-types --test src/lib/*.test.mjs
	cd "$(ROOT)/frontend" && npm run test:components
	cd "$(ROOT)/frontend" && npm run lint
	cd "$(ROOT)/frontend" && npm run typecheck

test-e2e:
	cd "$(ROOT)/frontend" && npm run test:e2e

build:
	cd "$(ROOT)/frontend" && NEXT_TELEMETRY_DISABLED=1 npm run build

generate-api-types:
	@schema=$$(mktemp --suffix=.json); types=$$(mktemp "$(ROOT)/frontend/src/lib/.api-types.XXXXXX.ts"); \
	trap 'rm -f "$$schema" "$$types"' EXIT; \
	(cd "$(ROOT)/backend" && "$(PYTHON)" -m app.main) > "$$schema"; \
	"$(ROOT)/frontend/node_modules/.bin/openapi-typescript" "$$schema" -o "$$types"; \
	mv "$$types" "$(ROOT)/frontend/src/lib/api-types.ts"

models-provision:
	"$(PYTHON)" "$(ROOT)/scripts/provision_models.py"

models-verify:
	"$(PYTHON)" "$(ROOT)/scripts/check_models.py"

models-status:
	"$(PYTHON)" "$(ROOT)/scripts/check_models.py" --status

models-serve:
	"$(PYTHON)" "$(ROOT)/scripts/dev.py" --models
