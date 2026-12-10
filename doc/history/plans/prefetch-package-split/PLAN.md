# Prefetch Package Split Plan

> Historical completed refactor record. See the [history index](../../README.md); current code and
> root contracts are authoritative.

Goal: split the god-module `src/yki/core/prefetch.py` (11,654 lines, 483 KB,
~250 top-level symbols; `PrefetchBufferService` alone spans L1895-11654 with
~180 methods) into a coherent `src/yki/core/prefetch/` package of focused
modules and collaborator classes, so that agents and humans can work on one
subsystem without loading the whole file.

This is a **pure structural refactoring**: zero behavior change, zero public
API change, zero contract change. Every stage must leave the offline test
suite green.

## Documents in this plan

| File | Content |
|------|---------|
| `PLAN.md` | This file: goal, constraints, working rules, stage overview, acceptance criteria. |
| `01-target-architecture.md` | Target package layout, collaborator class designs, import DAG, full symbol → module map. |
| `02-test-impact.md` | Complete inventory of the 38 affected test files + 1 helper, breakage classification, per-file fix instructions, patch-target mapping. |
| `03-execution-stages.md` | Sequential execution stages 0-11 with concrete steps, files, test edits, verification commands, commit messages, and the integrated execution record. |

## Non-goals (explicitly out of scope)

- No behavior changes and no dead-code removal beyond what moving requires.
  During the original split stages, discovered bugs were recorded as execution
  notes rather than opportunistically redesigned. Post-split review fixes must
  be added as an explicit follow-up stage in `03-execution-stages.md`.
- No changes to the `PrefetchBufferService.__init__` keyword signature (all 17
  kwargs stay; `src/yki/bot/app.py:265-283` must not need edits).
- No renames of the public API: `start`, `close`, `refresh_active_topic_modes`,
  `clear_user`, `request_pair_top_up`. `request_pair_top_up` is looked up by
  **string literal** via `getattr` in `src/yki/bot/conversation.py:746,1030` —
  renaming it is a silent runtime break.
- No moving of the sibling modules `yki.core.prefetch_work`,
  `yki.core.prefetch_observability`, `yki.prefetch_state` — they stay where
  they are.
- No changes to contract files (`PREFETCH_CONTRACT.md` etc.). Only `AGENTS.md`
  path/line references are updated at the final stage.
- **No live test runs.** Live tests spend real Vertex/OpenAI quota. This
  refactoring is verified by the offline suites only. A single optional live
  smoke nodeid at the very end requires explicit operator approval first.

## Hard compatibility constraints (from codebase analysis)

1. **`yki.core.prefetch` must remain importable** and re-export
   `PrefetchBufferService` — imported by `src/yki/bot/app.py:45` and
   `src/yki/bot/handlers.py:21`. This is the only production import; the split
   into a package with a re-exporting `__init__.py` keeps it working.
2. **Logger name must stay exactly `yki.core.prefetch`.**
   `LIVE_TEST_CONTRACT.md:292` captures token-limit markers from this logger
   name, and 9 integration test files use
   `caplog.at_level(..., logger="yki.core.prefetch")`, plus
   `tests/unit/test_live_parallel_support.py:1243` calls
   `logging.getLogger("yki.core.prefetch")`. The package therefore keeps **one
   shared logger object** `LOGGER = logging.getLogger("yki.core.prefetch")`
   defined in `constants.py`; every submodule imports it. Do NOT use
   `getLogger(__name__)` in submodules.
3. **Monkeypatched module constants must have a single canonical patch point.**
   Tests patch timing/retry tunables (`RECOVERY_POLL_INTERVAL_SEC`,
   `BATCH_DOWNLOAD_RETRY_BACKOFF_SEC`, ...). All such tunables move to
   `yki.core.prefetch.constants`, and **consuming code reads them as
   `constants.NAME` attribute lookups at call time** (import the module, not
   the name), so `monkeypatch.setattr(constants, "NAME", ...)` works from one
   place. The exact list is in `02-test-impact.md` §3.
4. **Test-facing re-exports.** The package `__init__.py` re-exports the names
   tests import from `yki.core.prefetch` (list in `01-target-architecture.md`
   §6). Executor classes are renamed to public names
   (`SequentialTargetExecutor`, `PreparedBatchTargetExecutor`,
   `DeletedCardRegenerationTargetExecutor`) and the two test files importing
   them are updated.
5. **Source-scanning guard tests** (4 files) read
   `src/yki/core/prefetch.py` by path or via `prefetch.__file__` and must be
   re-aimed at the package (glob `src/yki/core/prefetch/*.py` or
   `inspect.getsourcefile(symbol)`); see `02-test-impact.md` §5.

## Working rules for the executing agent

- Follow `AGENTS.md`: communication with the operator in Russian; code
  comments, commit messages, and this plan's artifacts in English.
- Execute stages **strictly in order**. Do not start a stage until the
  previous stage's verification is green and committed.
- After every stage run, in the foreground with explicit timeouts:
  - `.venv/bin/python -m pytest tests/unit -x -v`
  - `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load`
  - `.venv/bin/ruff check src/ tests/`
  - `.venv/bin/python -m pytest tests/live --collect-only -q`
- Formatting caveat from stage 0: repo-wide `ruff format --check src/ tests/`
  was not clean on the untouched branch with `ruff 0.15.11` (29 files would
  reformat, including the original `src/yki/core/prefetch.py`). This refactor
  therefore uses `ruff check` as the per-stage formatting/lint gate and avoids a
  repo-wide format rewrite unrelated to the structural split.
- Never run `tests/live` (see non-goals). Live-affecting risk is covered by
  keeping the logger name and public surface frozen.
- Moving code is **copy-verbatim**: keep method bodies, comments, and log
  messages character-identical except for the mechanical substitutions the
  stage prescribes (self-references, import paths, dependency handles).
  Nested closures move with their parent function.
- One commit per stage: `refactor(prefetch): stage N — <summary>`. Each stage
  must be independently revertible.
- **Every commit MUST be signed with the operator's hardware token. Never
  create an unsigned commit** (no `--no-gpg-sign`, no disabling `commit.gpgsign`).
  The executing agent does not commit autonomously: before each commit it
  stops, stages the changes, shows the exact `git commit` command and message,
  and waits for the operator's explicit go-ahead to run it, so the operator can
  confirm the hardware-token touch. This applies to every stage commit and any
  execution-record update.
- If a stage's suite goes red and the fix is not obviously mechanical, stop
  and report instead of improvising design changes.

## Stage overview (details in `03-execution-stages.md`)

| Stage | Content | Status |
|-------|---------|--------|
| 0 | Baseline: record green offline suite + lint on untouched tree | done |
| 1 | Convert to package; extract `constants`, `models`, `support`, `prompting`; fix constant-patching and source-scanning tests | done |
| 2 | Extract executors (`sequential_executor.py`, `batch_executor.py`), public renames | done |
| 3 | Extract `observability.py` + `context_hints.py` | done |
| 4 | Extract `checkpoints.py` (stage checkpoint engine) + `work_state.py` | done |
| 5 | Extract content pipelines: `lemma_forms.py`, `targets.py`, `topic_seeds.py` | done |
| 6 | Extract `units.py` (sequential validated-unit generator) | done |
| 7 | Extract batch processing: `batch_results.py`, `batch_rounds.py` | done |
| 8 | Extract recovery family: `live_runs.py`, `stage_rounds.py`, `batch_recovery.py`, `recovery.py` | done |
| 9 | Extract orchestration: `topup.py`, `deleted_cards.py`; slim `service.py` to a facade; narrow executor constructors | done |
| 10 | Docs (`AGENTS.md` §4/§19), guard-test finalization, full verification | done |
| 11 | Post-split review: remove package-root submodule imports and delete standalone status tracker | done |

## Acceptance criteria

- Offline suites green at every stage and at the end (baseline from stage 0;
  AGENTS.md §12 recorded 746 unit + 424 integration on 2026-06-27 — use the
  stage-0 numbers as the authoritative baseline).
- `ruff check src/ tests/` clean. Repo-wide `ruff format --check src/ tests/`
  is not an acceptance gate for this split because it was dirty on the stage-0
  untouched tree; do not run a broad format rewrite as part of this plan.
- `src/yki/core/prefetch.py` no longer exists; `src/yki/core/prefetch/` package
  exists with the layout of `01-target-architecture.md`; no module exceeds
  1,800 lines (target: most under 1,000).
- `PrefetchBufferService` in `service.py` is a composition root + facade;
  no business-logic subsystem remains inlined in it (lifecycle/wiring only).
- Zero edits needed in `src/yki/bot/app.py`, `src/yki/bot/handlers.py`,
  `src/yki/bot/conversation.py` (verify with `git diff --stat`).
- `rg -n "core/prefetch\.py" src tests Makefile pyproject.toml AGENTS.md`
  returns no hits outside historical `plans/` documents.
- Logger `yki.core.prefetch` still emits every record it emitted before
  (single shared LOGGER; spot-check via the 9 caplog-based integration files).
- No live test was executed.
