# Evaluation: reproducible inputs, honest measurements

## Frozen labels and execution

`make data` creates or verifies `smoke-v1` (10 authored cases) and `benchmark-v1` (100 authored cases), seed 731. These are dataset sizes, not completed runs. Authoring labels are independent of extraction outputs. Patient groups are unique; template families 1–3 belong to train, 4 to dev, 5 to test. Every run must select a split explicitly. Do not tune on test results.

`backend/app/evaluation/datasets.py` validates all files, paths, identities and split boundaries. The inventory hash covers input-file hashes; **the full manifest-byte SHA-256 also covers labels**. Evaluations pin the latter. Only document paths/bytes reach normal ingestion and extraction; labels are used by the evaluator after processing, not placed in prompts, retrieval or runtime field extraction. Evaluation cases are separate from ordinary review cases.

The current `scripts/run_evaluation.py` implements `enqueue`, `run` and `show`. Use a dedicated state directory: active policy IDs/hashes must exactly match the selected frozen manifest, with no extra active policies. The runner does not secretly import or replace policies. For example, from the repository root:

```sh
export INTAKE_DATA_DIR="$(pwd)/var/evaluation-stage5"
make data
make migrate
(cd backend && .venv/bin/python -m app.retrieval.service ../data/synthetic_policies)
backend/.venv/bin/python scripts/run_evaluation.py enqueue \
  --dataset smoke-v1 --split test --configurations baseline
# Copy the returned evaluation ID:
EVALUATION_ID='paste-returned-id-here'
backend/.venv/bin/python scripts/run_evaluation.py run "$EVALUATION_ID"
backend/.venv/bin/python scripts/run_evaluation.py show "$EVALUATION_ID"
unset INTAKE_DATA_DIR
```

Do **not** run the CLI `run` command alongside `make dev` or any other worker. It drains normal durable jobs serially (not only this evaluation's jobs), so use isolated state and stop other workers first. `enqueue` queues without inference; `show` prints persisted JSON. Interrupted execution retains durable work and can be resumed. One active evaluation is allowed at a time.

After real model verification succeeds, a paired request uses the same existing flags:

```sh
backend/.venv/bin/python scripts/run_evaluation.py enqueue \
  --dataset benchmark-v1 --split test --configurations baseline improved
```

Run it in the same deliberately isolated environment with the benchmark's listed policy files seeded, and with the pinned loopback Ollama service running. Then use the returned ID with `run`/`show`. Do not infer worker/API/UI integration or benchmark completion from these commands; those paths require separate integration validation. Inspect CLI `--help` and persisted reports when the in-progress runner changes.

## Metric definitions

`backend/app/evaluation/metrics.py` is the scoring authority. Rates carry numerator, denominator, status and reason; **undefined is `null`/`N/A`, never zero or perfect**. Missing/failed cases remain in the selected split and any genuine partial outputs are scored.

| Measure | Denominator / interpretation |
| --- | --- |
| Field precision, recall, F1 | Micro TP/FP/FN over normalized consolidated values. Wrong non-null claims count FP + FN; omitted non-null labels count FN; invalid claimed values remain FP. |
| Field accuracy / exact match | Accuracy: authored field slots plus extra claimed fields. Exact match: all selected cases; failures are never exact. Null gold requires abstention, not invention. |
| Critical error rate | Errors / labeled slots among patient name, birth date, member ID, payer, requested service and referring provider; missing critical values are errors. |
| Document/page classification | Unique source SHA-256 documents/pages (authored copies excluded), including unexpected output units. Macro F1 has a fixed explicit class denominator, absent-class F1 = 0; document classes include `mixed`. `unknown` is both a real class and reported abstention. |
| Evidence correctness | Exact: raw value, exact quote, verified flag, matching document hash/page/page ID. Page-only correctness omits quote/verified checks. Denominator: expected source-field slots plus extra/duplicate predicted slots, using one-to-one counts. Precision uses emitted observations; recall uses expected slots. |
| Mismatch precision/recall/F1 | Unique logical finding keys; duplicates are mapped from `duplicate_names`. Policy findings are excluded and reported separately. Unmapped outputs stay false positives. |
| Retrieval | Actual policy IDs, first-occurrence deduplicated; binary Recall@K and nDCG@K (default K=5), MRR over the supplied ranking. Mean over queries with relevant labels. No relevant labels = N/A. An unmeasured successful query makes the aggregate N/A; a failed unmeasured query counts as an empty ranking, not an exclusion. |
| Requirement accuracy | Independently labeled requirement statuses only. No independent labels = N/A; policy outputs cannot supply their own gold answers. |
| Task completion, correction, escalation | Measured outcome signals / observed cases, with unmeasured cases exposed. A processed packet does not imply human task completion or approval. The current unattended runner supplies no human outcome measurements. |
| Unsupported claim rate | Assessed unsupported claims / all assessed claims in the declared scope. No assessment = N/A, not a zero hallucination rate. The current runner does not assess claims. |
| Failure / retry rate | Failure: absent or `Failed` result / all selected cases. Retries: total observed retries / cases with measured retry counts, with missing telemetry exposed. Attempt failure categories preserve trace/code evidence. |
| Latency | Observed cases, including measured failures. Mean and nearest-rank p95. Runner scope: first persisted trace start to last trace end, including inter-node/retry gaps, excluding initial queue wait and final publication. Missing attempt duration = N/A. This is not browser end-to-end latency. |
| Monetary cost | N/A without an actual cost measurement; local CPU execution is not claimed to be free. |

Normalization is shared pure conservative normalization, not extractor-derived labeling: Unicode/whitespace normalization, casefold text, uppercase codes, member-ID spacing/hyphen handling, and valid calendar dates; ambiguous dates abstain. Reports retain configuration/source identities, per-case counts, traces and differences for inspection rather than only a headline score.

## Limitations and current evidence

Synthetic templates, fixed administrative grammar and small splits are not representative clinical/insurance validation. Baseline scans can abstain; improved OCR/LLM can still fail, misclassify or return grounded-but-wrong values. Lexical/dense/reranker scores are not confidence probabilities. Presence checks do not establish medical necessity, benefits or coverage. Fixed-class macro averages may be low when classes are absent; keep class support beside the aggregate.

Do not silently drop failures, replace N/A with zero, mix different frozen hashes/configurations, or label unavailable improved runs as baseline. Compare both configurations on the same frozen split and inspect measured denominators. Memory peaks, power use, monetary cost, human correction effort and clinical utility are not established by the current unattended report.

## Measured result: paired test-split run

One paired evaluation of `benchmark-v1`, test split (template family 5, 20 cases, 40 runs), completed on 2026-12-06 with every run in the `completed` state. The persisted report is `var/evaluation-stage5-report.json` (local gitignored artifact; evaluation `391d8e9f-b0d7-46e5-94ca-438ac795cb45`, manifest SHA-256 `d89b9f3f2188f33ae150bbf3af5220162f5b20660bc7b7419418d27b08548551`). Hardware: Intel Core i5-12450H, 12 logical CPUs, CPU only. Baseline is `baseline-2` (extractor `label-fields-1`, retrieval `bm25-plus-1`); improved is `improved-1` (adapter `local-intelligence-4`, retrieval `hybrid-rrf60-rerank20-uncalibrated-1`, Ollama 0.13.5, `qwen2.5:0.5b-instruct-q4_K_M`). Each case is four documents, 82 unique documents in the split.

| Measure | Baseline | Improved |
| --- | --- | --- |
| Runs completed | 20 of 20 | 20 of 20 |
| Document classification accuracy | 78 of 82 | 81 of 82 |
| Document classification macro F1 (7 fixed classes) | 0.698 | 0.711 |
| Documents left as `unknown` | 4 | 1 |
| Field precision (true positives over predicted) | 1.000 (215 of 215) | 1.000 (215 of 215) |
| Field recall (true positives over labelled slots) | 0.982 (215 of 219) | 0.982 (215 of 219) |
| Cases with every field exact | 16 of 20 | 16 of 20 |
| Critical-field errors | 4 of 120 | 4 of 120 |
| Field abstentions (labelled as abstention: 1) | 5 | 5 |
| Evidence correctness, exact | 622 of 654 | 646 of 654 |
| Evidence precision, exact | 1.000 (622 of 622) | 1.000 (646 of 646) |
| Mismatch precision | 0.196 (9 of 46) | 0.500 (9 of 18) |
| Mismatch recall | 0.692 (9 of 13) | 0.692 (9 of 13) |
| Mismatch F1 | 0.305 | 0.581 |
| Retrieval Recall@5, MRR and nDCG@5 (identical values) | 0.800 (16 of 20) | 0.950 (19 of 20) |
| Failed cases | 0 of 20 | 0 of 20 |
| Retries | 0 | 0 |
| Mean processing latency | 1.13 s (range 0.78 to 1.45 s) | 93.8 s (range 42.9 to 129.7 s) |
| Requirement accuracy | N/A: no independent requirement labels | N/A |
| Task completion, correction, escalation | N/A: no human outcome signals | N/A |
| Unsupported claim rate | N/A: no claim assessment | N/A |
| Monetary cost | N/A | N/A |

How to read it:

- **The two configurations extracted the same fields.** All four missed labels and all four critical-field errors sit on the same four packets in both. Across the 20 improved runs the local model returned 190 candidates that passed source validation; **none added a field the label rule had not already found**, and 177 candidates were rejected. On these label-led synthetic packets the model adds nothing to field recall.
- **Improved changes classification, mismatch findings and retrieval, on the same three packets.** The split holds 8 clean packets and 4 each with a missing document, a field conflict or low-quality pages. OCR read the three low-quality clinical notes that baseline left `unknown`, which also raised exact evidence from 622 to 646 of 654 slots; the one unreadable note stays `unknown` in both. On those same three packets the hybrid ranking placed the applicable policy first where the lexical ranking did not, and the false mismatch findings on them fell from 9 or 10 each to at most 1 (37 to 9 across the split). Recall of true mismatches is unchanged at 9 of 13, so 4 labelled mismatches are still not reported.
- **The cost is time.** The improved configuration took about 83 times longer per packet on this machine. Latency covers worker traces only; it is not browser end-to-end time.
- The test split has 20 authored cases from one template family, and the templates are synthetic, so these figures do not predict behaviour on real referral paperwork.

An earlier paired attempt (`var/evaluation-stage5-report-interrupted.json`, evaluation `a602df4b-feba-411b-8830-ae1f96ac7c82`) stopped 39 of 40 runs; its one improved run failed with `Local Ollama is unavailable at 127.0.0.1:11434` because the model server had been stopped during the run. It is kept as a record and is not the result above. An older report under a previous adapter (`local-intelligence-3`, superseded) is also retained and must not be compared with this one.
