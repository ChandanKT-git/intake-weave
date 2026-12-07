# Architecture and boundaries

## Local data flow

```text
Next.js UI :3000 -> /api proxy -> FastAPI :8000 -> SQLite + original bytes
                                                   |
                                             durable job queue
                                                   |
                                               one worker
                                                   |
parse -> classify -> extract -> validate_evidence -> reconcile -> retrieve
      -> validate_requirements -> summarize -> await_review
```

`backend/app/agent/graph.py` defines the bounded workflow; `jobs/worker.py` executes it and holds the node functions themselves (there is no separate `nodes.py` or `tools.py`). The node order is fixed in code, and the local model is only ever asked for one schema-validated extraction response: it is given no tools, so it cannot run commands, fetch URLs or change a case. Page OCR lives in `backend/app/ingestion/ocr.py`. The API enqueues work rather than running model inference in request handlers. The SQLite job repository handles leases, heartbeat, retries and supersession. Per-node artifacts and traces preserve the configuration hash and input revision; incompatible checkpoints are rejected, not reused. Publication checks that the case revision and current run still match.

Inputs are explicitly acknowledged synthetic packets (PDF, PNG, JPEG), synthetic policy text/digital PDFs and reviewer actions. Outputs include immutable original document versions, page text/geometry, field observations and rejected candidates, reconciled fields, findings, ranked policy passages, requirement states, traces and audit events. SQLite/state defaults to `var/`; model assets have fixed project-local paths. There is no cloud inference dependency or autonomous clinical action.

## Evidence and review

- Originals are byte-hashed and stored as versions; reprocessing creates a new run. Existing machine observations and run results are not rewritten by reviewer corrections.
- Evidence identifies its run/document version, page, exact quote, source-text SHA-256 and exclusive Unicode-code-point offsets. Geometry uses normalized unrotated cropbox coordinates. The frontend must translate offsets/rotation, not guess highlights.
- Accepted candidates must match their immutable source page; absent or ambiguous local-LLM quotes are rejected. Text grounding proves source correspondence, **not semantic or clinical correctness**. OCR can still misread the source image.
- Conservative normalization preserves uncertainty; contradictions are not resolved by arbitrary last-write-wins. Unknown/unreadable content cannot count as verified absence.
- Corrections are append-only reviewer overlays. Source selections are revalidated; manually supplied unsupported text cannot become verified merely because a user typed it. Approval is revision-bound. Material document, policy or review changes invalidate prior approval; human actions and reasons are audited.

## Synthetic policies

The strict `synthetic-lines-1` parser supports presence requirements only. Example:

```text
Synthetic demo only
ID: SYN-ADMIN-001
Version: 1.0
Service: Cardiology consultation
Payer: Synthetic Horizon Health
Effective from: 2025-01-01
Required document: referral_form
Required field: member_id
```

All five metadata keys must occur exactly once and be nonempty. The synthetic disclaimer is exact/case-sensitive. Document targets are `referral_form`, `clinical_note`, `insurance_card`, `service_order`, `lab_report`; fields are the extractor's supported keys (see the complete fixtures under `data/synthetic_policies/`). Unknown prose/targets remain **unsupported** requirements rather than inferred rules. Only the parser's explicitly allowed disclaimer sentences are ignored. There are no numeric clinical thresholds, benefit promises or coverage rules.

Import accepts readable UTF-8 `.txt` or digitally readable `.pdf`, stores source bytes/text/hashes and versioned passages, and activates a new version. `make seed-policies` skips content hashes already imported; it is not automatic startup behavior. Each run freezes the full active policy-version set at enqueue time, including an explicit empty snapshot. Later policy edits never retroactively alter that run's sources.

Applicability requires grounded, unambiguous service/payer and one effective policy in the snapshot as of run creation. Retrieval ranks supporting passages; it does not decide policy truth. Requirement states are `satisfied`, `missing`, `unverified`, or `unsupported`. Policy validation `completed` means requirements could be evaluated, **not** that all are satisfied or a referral is approved. Missing, conflicting, unreadable or unsupported evidence blocks automatic certainty.

## Baseline, improved and limits

Baseline uses PyMuPDF digital extraction, label rules and BM25. Scanned/unreadable pages remain visibly uncertain rather than receiving invented text. Improved uses pinned PaddleOCR, Qwen via loopback Ollama, MiniLM embeddings and a MiniLM cross-encoder. Hash/version verification and real inference gate improved availability. Reranker logits are uncalibrated scores, not probabilities; extraction confidence is not a measured probability.

Improved extraction is additive. The label rule runs first; a local-LLM candidate is added only when it passes the same source validation and the rule did not already find the same field, value and text span. Each observation records its own method (`label-rule` or `local-llm`), and the extract trace counts model candidates validated and added. Grounding proves the model copied text that is on the page, not that it chose the right field for it. A missing asset or a failing adapter fails the job; it never substitutes baseline output.

Default ingress bounds: 20 files per packet, 20 MiB per file, 60 pages per file, 20 million image pixels, 45-second parser timeout. Limits are in `core/config.py`. OCR is isolated with a 240-second per-file wall timeout, 6 GiB address-space limit and 900-second CPU limit; rendered OCR inputs are bounded to 8 million pixels/4000-pixel edge. Model libraries use four CPU threads; LLM requests specify zero GPU layers, four threads, 2048 context tokens and 768 output tokens with a 120-second request timeout. One worker processes serially, but a document can require multiple LLM requests. These are bounds, **not** a measured RAM/runtime guarantee for the whole app.

Loopback binds, trusted-host/origin checks, bounded input and offline adapters reduce exposure; they are not authentication, encryption, an OS network sandbox or a production security review. Do not expose these services or load real records. Evaluation labels stay outside extraction inputs; see [evaluation.md](evaluation.md).
