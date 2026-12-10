# Audit S04: Batch collector (Vertex Batches API, GCS, JSONL) - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-10. Scope status: complete.
Files: `src/yki/llm/batch_collector.py` (1,144 - line by line), `src/yki/llm/prompts.py`
(874 - review only: builders/substitutions), `scripts/vertex_batch_jobs.py`
(1,021 - review only: status-semantics convergence).
Baseline: 50/50 `test_batch_collector.py` tests pass.

## Summary for later sessions

- Collector is careful: detached phases are cleanly separated, `$ref`/`$defs` inlining
  is correct (cycles -> loud ValueError), bucket auto-create is robust to interprocess
  race, output-row parsing is tolerant (garbage rows skipped with warning),
  `finishReason` is preserved (section 16), usage is tolerant to extra Vertex fields.
- **S03 handoff closed positively**: `fork()` shares `_token_usage_totals` object with
  parent - batch usage from forks enters client totals.
- Main finding: **positional stitching `custom_ids` <-> input JSONL rows** when
  rebuilding lookup in resume path (F-04-1) - order drift silently misattributes results
  between targets. S05/S08 cross-check outcome: current order is consistent, no drift
  found - risk is an unlocked invariant.
- Result matching is based on sha256 fingerprint of request echo: any Vertex-side echo
  format change zeroes matching for a whole batch (F-04-2).
- For S05/S07/S08: verify that `request_keys_json` persists custom_ids strictly in the
  order of source JSONL rows (input F-04-1); resuming an already downloaded job sums
  usage again (F-04-3).
- `_poll_until_done` is infinite by design, but correctly cancellable (sleep +
  to_thread-await); no domain state is written on CancelledError - section 16 invariant
  is satisfied at this layer.

## Findings

### F-04-1: Positional stitching of custom_ids with input JSONL rows on resume - unlocked order invariant, risk of wrong attribution [MEDIUM] [confidence: medium]
- Where: `src/yki/llm/batch_collector.py:824-839` (`_rebuild_resume_request_lookup`:
  `zip(custom_ids, request_lines, strict=True)` after checking only EQUAL ROW COUNT);
  consumers: `resume_job` (`:236-296`), `build_request_lookup_from_gcs_input`
  (`:423-437`).
- What happens: rebuilt lookup is built as
  `fingerprint(request_lines[i]) -> BatchRequest(custom_id=custom_ids[i])`. If the order
  of custom_ids persisted in checkpoint `request_keys_json` differs from the input JSONL
  row order (for example, serialization from set/dict, sorting during write, different
  reconstruction order in recovery), then result of request X receives custom_id of
  request Y. The only control is count equality - dangerous permutation with equal count
  is not detected. No current attribution corruption was found (S05/S08 cross-check):
  requests are created in target-reservation order, recovery reconstructs custom_ids
  `ORDER BY id` (submit order), checkpoint jobs are single-item (N=1); count mismatch
  gives loud RuntimeError (`:824-828`), and the replay recovery path falls back to
  persisted fingerprints when positional reconstruction fails (`prefetch.py:2923-2932`).
- Impact: worst class - silent content substitution: unit generated for one target is
  finalized under another (wrong card in shared_pool). For single-request checkpoint jobs
  (dominant resume path), risk is zero; for multi-request resume, risk exists only if the
  order invariant breaks. It currently holds but is not locked by code or tests.
- Fix plan: remove positional assumption - persist `{custom_id: fingerprint}` pairs in
  `request_keys_json` (fingerprint is already computed during preparation) and build
  lookup from them; or on resume recompute fingerprints and stitch through the saved
  mapping. Add test: reversed custom_ids -> attribution unchanged (after fix) / detected
  as error.
- S05/S08 handoff outcome: custom_id write order and reconstruction paths checked -
  invariant currently holds but remains implicit (S08: "ORDER BY id == submit order, not
  locked by test").
- Fixed: 3dd1e67 (FS02) - architectural option: attribution by persistent
  {custom_id: fingerprint} pairs; positional zip remains only for N=1; multi-request
  without fingerprints -> loud error.

### F-04-2: Result matching by request-echo fingerprint - single failure point on Vertex echo format (resilience risk, not current defect) [LOW] [confidence: medium]
- Where: `src/yki/llm/batch_collector.py:618-626` (`_request_fingerprint` - sha256 of
  canonicalized JSON), `:964-975` (`_parse_results`: unmatched row -> warning + skip).
- What happens: there is no current defect - this finding is about architectural
  fragility of matching against undocumented (non-contractual) Vertex behavior.
  Tolerance for extra fields is implemented for the `response` part, but fingerprint is
  computed from ECHO `request` part. If Vertex starts returning echo with any mutation
  (added default field, number/unicode normalization), fingerprints stop matching for
  ALL rows in the batch -> whole batch becomes "Skipping unmatched batch output line" ->
  all targets become `missing_result`. Self-recovery exists (per-target sequential retry,
  section 16), but this silently loses an entire batch cycle of cost and time on every
  top-up.
- Fix plan: (a) when unmatched > 0, log ERROR with unmatched row count (currently warning
  per row); (b) when 100% unmatched and row counts match, raise a distinguishable loud
  "echo format changed" error for operator (NOT positional fallback matching: output
  JSONL order is not guaranteed, positional stitching would turn fail-loud into silent
  wrong attribution); (c) test with "mutated echo" (extra field in request) - degradation
  should be loud, not quiet skip of all rows.
- Fixed: 3dd1e67 (FS02) - typed BatchEchoMismatchError + ERROR summary.

### F-04-3: Re-downloading an already counted job doubles usage counters [LOW] [confidence: high]
- Where: `src/yki/llm/batch_collector.py:288-294` (`resume_job` -> `_merge_token_usage`),
  `:226-232` (`poll_and_download` -> same).
- What happens: every download counts usage and `batch_jobs += 1`. If a job is downloaded
  twice (reconciliation downloaded results, then replay path downloads again; or repeated
  resume after an error after download stage), usage doubles. Counters are used for live
  run cost reports - systematic overstatement in recovery scenarios.
- Fix plan: keep set of already-counted job_name in collector and skip repeated merge;
  or document "accounting by download fact".
- Fixed: 8953ceb (FS01)

### F-04-4: Duplicate rows in output JSONL overwrite with the last record [LOW] [confidence: high]
- Where: `src/yki/llm/batch_collector.py:977-1024` -
  `results[req.custom_id] = ...` without checking existing key; error row (`status`) can
  overwrite a successful row.
- Fix plan: on repeated fingerprint match, prefer record with `parsed is not None`; log
  duplicate.
- Fixed: 3dd1e67 (FS02)

### F-04-5: `submit_and_wait` loses requests on submit error [LOW] [confidence: high]
- Where: `src/yki/llm/batch_collector.py:189-193` - `self._pending.clear()` BEFORE
  `submit_requests`; exception in submit -> requests lost without trace.
- Impact: runtime uses `submit_detached`/`submit_requests` with explicit lists;
  `add_request`+`submit_and_wait` path is helper-only; hazard for future code.
- Fix plan: clear pending after successful submit or restore in except.
- Fixed: 3dd1e67 (FS02) - clear strictly after successful submit_detached (re-submit
  after job creation would violate C22).

### F-04-6: `_last_output_blob_paths` is dead write-only attribute [LOW] [confidence: high]
- Where: `src/yki/llm/batch_collector.py:411` - assigned on every download, never read
  (checked by grep in src and tests), not declared in `__init__`.
- Impact: no functional impact; misleading (looks like mechanism for GCS cleanup, which
  does not exist).
- Fix plan: delete or actually use in `--cleanup-gcs` path.
- Fixed: 3d5c6e4 (FS13)

## Checked - no issues found

- **Detached lifecycle**: `prepare_and_upload` (under `_submit_lock`, bucket-ensure ->
  build payloads -> upload -> trace) / `create_vertex_job` / `poll_job` /
  `download_results` - phases are clean; upload exception is traced and raised; GCS
  artifacts are not auto-cleaned - documented (section 16, `--cleanup-gcs`).
- **`_poll_until_done`**: infinite wait by design (sections 16/19); correctly cancellable
  (`asyncio.sleep` + await on `to_thread`); `batches.get` thread will finish in the
  background after cancellation with no consequences; no domain writes on cancellation.
- **Bucket auto-create**: exists -> create -> except -> re-check exists - interprocess
  409 race handled.
- **Schema inlining**: cyclic `$ref` -> loud ValueError; non-local `$ref` rejected;
  `$defs` removed at every level; sibling keys on `$ref` merge over resolved schema
  (correct semantics); JSON pointer decodes `~0`/`~1`.
- **Duplicate request guard**: identical payloads in one batch -> loud ValueError during
  preparation (not silent fingerprint conflict).
- **Result parsing**: unreadable rows -> skip with warning; `status` rows ->
  BatchResult.error; missing response body -> error; empty content -> error;
  `finishReason` for all candidates preserved as tuple (section 16 OK - MAX_TOKENS
  reaches client retry); usage tolerant to dict/SDK object and extra fields
  (`billablePromptUsage`, etc. ignored through .get).
- **`PARTIALLY_SUCCEEDED` = success**: partial results processed, missing custom_id moves
  to missing_result downstream - aligned with retry policy section 16.
- **`fork()`**: shares usage object (S03 handoff OK), bucket flag snapshotted, locks
  separate (parallel batch rounds are not serialized against each other - correct).
- **Traces**: prepared-batch and per-item are best-effort (nested try/except);
  stable trace_id deduplicates resume rewrite (original preserved, C23).
- **prompts.py**: all templates use `str.format` with named placeholders - braces in
  SUBSTITUTED values (lemmas, JSON plans) are safe (format does not parse substituted
  text); `_to_pretty_json` with `sort_keys=True` - fingerprint determinism; builders have
  no dangerous f-string injection.
- **scripts/vertex_batch_jobs.py**: TERMINAL_STATES identical to collector set -
  operator status decisions align with runtime.
- 50/50 tests pass.

## Passed to other sessions

- **S05**: F-04-1 - verify order of persisting custom_ids in `request_keys_json`
  (`_decode_stage_request_keys`/`_ensure_checkpoint_batch_job_id`) and uniqueness of
  request in checkpoint jobs; F-04-3 - whether path exists "reconciliation downloaded ->
  replay downloaded again".
- **S07**: multi-request resume for batch round (`_recover_single_batch_job` ->
  `resume_job` with request_lookup from GCS input): confirm/refute F-04-1 reachability on
  runtime path.
- **S11**: F-04-6 - link with `--cleanup-gcs` task (dead blob-path mechanism).

## Not covered

- Deep reading of all prompts.py templates as text (prompt quality is out of audit scope
  by definition).
- `scripts/vertex_batch_jobs.py` beyond status semantics (operator tooling).
