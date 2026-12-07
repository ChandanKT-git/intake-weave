# intake-weave

A local-first, synthetic referral operations and source-evidence review workbench. **Not for real patient records, clinical decisions, eligibility, or coverage determinations.** A completed processing run is not an approval; human review is required.

## Overview

`intake-weave` ingests multi-document referral packets (PDF, PNG, JPEG), extracts structured fields with verifiable source spans, reconciles conflicts conservatively across documents, retrieves applicable synthetic policies, and surfaces every claim alongside clickable PDF/OCR bounding-box highlights for human sign-off.

- **Source-grounded, fail-closed extraction**: Every accepted field observation is pinned to an immutable document version, page, source-text SHA-256, Unicode code-point offsets, and normalized cropbox coordinates; ungrounded or ambiguous local-LLM candidates are rejected.
- **Durable workflow & append-only review**: Next.js 16 / React 19 UI communicates with a FastAPI + SQLite/Alembic backend and a serial job worker executing a bounded LangGraph workflow (`parse -> classify -> extract -> validate_evidence -> reconcile -> retrieve -> validate_requirements -> summarize -> await_review`). Reviewer corrections are append-only overlays and approvals are revision-bound.
- **Zero-cloud baseline & optional local ML/LLM mode**: Runs out of the box with deterministic PyMuPDF + label rules + BM25, or with pinned local PaddleOCR, `qwen2.5:0.5b` via loopback Ollama, `all-MiniLM-L6-v2` FAISS vectors, and a `ms-marco-MiniLM-L-2-v2` cross-encoder reranker.
- **Honest paired evaluation**: Includes a seeded synthetic benchmark (`benchmark-v1`, 100 cases) with strict split isolation and measured trade-off reporting rather than black-box accuracy claims.

![Referral queue](docs/assets/referral-queue.png)
![Case workbench and evidence viewer](docs/assets/case-workbench.png)

## Stack & architecture

- **Frontend**: Next.js 16 (React 19, TypeScript), Tailwind CSS, TanStack Query, `react-pdf`, generated OpenAPI types (`openapi-typescript`)
- **Backend**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 + Alembic (SQLite), LangGraph, PyMuPDF, `rank-bm25`
- **Optional local intelligence (`--extra improved`)**: PaddleOCR / PaddlePaddle, `sentence-transformers`, `faiss-cpu`, pinned local Ollama (`qwen2.5:0.5b-instruct-q4_K_M`)
- **Testing & QA**: `pytest`, `vitest` + Testing Library, Node `--test`, Playwright + `@axe-core/playwright`, ESLint, `tsc`, `ruff`

See [architecture](docs/architecture.md) for the full pipeline, evidence provenance guarantees, policy parser boundaries, and resource limits.

## Reproducible local setup

Use Linux x86-64, Python **3.12** managed by [uv](https://docs.astral.sh/uv/), Node.js **22.23+ or 24**, npm and GNU Make. The backend `uv.lock` and frontend `package-lock.json` are the dependency authorities. Model provisioning also needs network access and enough disk space for the pinned assets and Ollama archive (the archive alone may approach 2.1 GB). OCR verification uses the `DejaVuSans.ttf` system font.

From the repository root:

```sh
make setup                 # uv sync --locked --python 3.12; npm ci
make data                  # create OR byte-verify both frozen datasets
make seed-policies         # includes migrate; explicit synthetic policy import
make dev-check             # checks executables and ports, launches nothing
make dev
```

Open **http://127.0.0.1:3000**. The supervisor starts exactly three app services: Next.js on `127.0.0.1:3000`, FastAPI on `127.0.0.1:8000`, and one serial worker. The API applies migrations at startup; Next proxies `/api` to the loopback API. Upload only fictional PDF/PNG/JPEG packets and explicitly acknowledge synthetic data. Sample packets are under `data/synthetic_packets/`.

Ctrl-C or SIGTERM stops only process groups started by this invocation (TERM, then bounded KILL cleanup). Occupied ports fail clearly; no shared service is killed or port silently changed. Unexpected child exits fail the supervisor and stop its siblings. Listening-port readiness is not an end-to-end health test. Do not run another worker or `run_evaluation.py run` alongside this worker. No process supervisor can clean up after it itself receives SIGKILL.

The optional root `.env` may be copied from `.env.example`; defaults need no copy. Only supported `INTAKE_*` backend settings belong there. Use an **absolute** `INTAKE_DATA_DIR` for alternate state, since processes have different working directories. Default SQLite/originals live under `var/`. Local model paths remain `var/models` and `var/ollama` regardless of `INTAKE_DATA_DIR`. No frontend environment variable is required.

`make data` uses seed 731 with 10 smoke fixtures and 100 benchmark fixtures. These are fixture sizes, not measured results. Identical existing fixtures are accepted. Modified, incomplete or differently generated datasets are refused, never overwritten; use `scripts/generate_dataset.py --output` with a new directory for experiments rather than deleting frozen data.

## Optional improved local models

Baseline requires no model downloads: digital parsing, deterministic extraction, conservative reconciliation and BM25 retrieval. Improved adds local OCR, local LLM candidates, dense retrieval and reranking. Extraction is additive: the label rule runs first and a model candidate is kept only when it passes the same source validation and adds text the rule did not find; each observation records its own method, and the extract trace counts model candidates validated and added. A missing model or a failing adapter fails the job; it never silently falls back to baseline.

```sh
make setup-improved        # uv sync --locked --python 3.12 --extra improved; npm ci
make models-provision      # explicit downloads; never part of dev/inference
make models-serve          # keep foreground in a separate terminal
```

In another terminal:

```sh
make models-verify         # actual OCR, embedding, reranker AND LLM smoke inference
make models-status        # inspect hashes/versions/marker, no inference
(cd backend && INTAKE_REAL_MODEL_TESTS=1 .venv/bin/python -m pytest tests/test_improved_workflow.py -k real_improved -v)
make dev
```

The server uses the provisioned **Ollama 0.13.5** binary at `var/ollama/bin/ollama`, local models at `var/ollama/models`, loopback port 11434, cloud disabled, one loaded model and one parallel request. It does not use a globally installed daemon or pull a model on startup. The pinned model is `qwen2.5:0.5b-instruct-q4_K_M`; exact digests and Hugging Face snapshot revisions are in `backend/app/intelligence/providers/assets.py`. Inference adapters force local/offline loading; this is not a network sandbox. Improved therefore uses the three app services **plus** the separately owned Ollama service.

`check_models.py` writes `var/models/verified.json` only after all real inference assertions pass; full verification invalidates an old marker first. Restart the app after provisioning/verification. Runtime commands deliberately use `backend/.venv/bin/python`, not `uv run`, which could resync away optional packages. Running `make setup` later intentionally returns the environment to baseline dependencies.

The opt-in workflow tests use isolated temporary databases and actual adapters on digital packets and a mixed digital/scanned PDF. They check persisted evidence with verified source spans, OCR boxes/page pins, the real model's validated candidate count in the extract trace and policy retrieval; they are skipped in the ordinary suite and fail rather than silently downgrade if models are unavailable.

**Paired benchmark summary (`benchmark-v1`, test split, 20 cases / 40 runs):** see [evaluation](docs/evaluation.md) for the full protocol, metric denominators, hardware specs, and caveats. On CPU (`local-intelligence-4`), both configurations achieved `1.000` field precision and `0.982` field recall (the local 0.5B LLM added `0` fields beyond the label rule), while improved mode read 3 low-quality documents that baseline left `unknown`, reduced false mismatch findings from `37` to `9` (mismatch F1 `0.305` → `0.581`), and increased retrieval Recall@5 / MRR / nDCG@5 from `0.800` (`16/20`) to `0.950` (`19/20`), at ~83× higher mean worker latency (`93.8 s` vs `1.13 s`). These are results on synthetic templates, not evidence about real referral paperwork.

## Checks and contracts

```sh
make test-backend          # pytest
make test-frontend         # Node evidence + component tests, ESLint, TypeScript
make test                  # both groups
make build                # Next production build; not a browser test
make generate-api-types   # current FastAPI OpenAPI -> frontend/src/lib/api-types.ts
backend/.venv/bin/python scripts/dev.py --help
```

API types are generated without a running API, using the installed local `openapi-typescript`; output is replaced only on successful generation. `make help` lists all targets. These commands are instructions, not a claim they have all passed.

`make test-e2e` runs desktop and mobile Chromium acceptance tests against the real app at `127.0.0.1:3000`, using an installed Google Chrome. It creates synthetic cases, corrections and approvals; it does not mock the API. Use a separate state directory: with app ports free, run `INTAKE_DATA_DIR="$(mktemp -d)" make seed-policies dev` in one terminal and `make test-e2e` in another. Stop any other app worker before starting that supervisor. Each project run covers four referral workflows (evidence, correction, approval, replacement and historical links; browser back and forward between the filtered queue and an evidence link; missing evidence blocking direct approval; a corrupt original staying failed through an explicit retry), one baseline development-evaluation run with its JSON download and read-only evidence links, and five accessibility checks (seven-route layouts from 320 to 1920px, Axe WCAG A/AA checks at 1440, 390 and 320px, reduced motion, keyboard upload focus, validation and dismissal, immutable evidence navigation with mobile return focus, landscape doubled-text reflow and failed-upload input preservation).

The latest full run, on 2026-12-07 with the pinned model server running and `INTAKE_REAL_MODEL_E2E=1` set, passed 21 of 22 tests and skipped one: the real OCR highlight check across zoom levels runs on desktop only. To run that check alone, start `make models-serve` and run `cd frontend && INTAKE_REAL_MODEL_E2E=1 npm run test:e2e -- ocr-highlights`; without the variable it is skipped. The back/forward test exposed a real defect that is now fixed: returning to the queue always refetches it, so a referral created elsewhere appears at once. An earlier isolated Chrome check passed at actual 200% browser zoom across all seven routes, including keyboard upload validation and evidence selection; its 1440px window reported a 720px layout viewport.

See [architecture](docs/architecture.md) for evidence, policy and resource boundaries and [evaluation](docs/evaluation.md) for exact runner commands, label isolation, denominators and limitations.
