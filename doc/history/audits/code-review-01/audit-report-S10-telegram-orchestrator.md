# Audit S10: Telegram layer and lesson orchestrator - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-11. Scope status: **complete**.
Zones (from `8ab4aec`): `bot/conversation.py` (whole), `bot/handlers.py` (whole),
`bot/app.py` (whole), `bot/keyboards.py`, `bot/middleware.py`, `core/session.py` (whole),
`core/message_formatter.py`, `core/srs.py`, `core/models.py`, `adapters/telegram.py`,
`audio/tts.py`, `__main__.py`; targeted - `db/repo.py` (`get_due_cards`, cursor,
active_session_state) and `db/shared_pool_repo.py` (`get_next_card_after`,
`mark_card_presented`); checked against integration tests
`test_session_orchestrator_integration.py`, `test_tts_service.py`,
`test_telegram_chunking.py`.

## Summary for later sessions

- **Architectural fact that removes a whole class of races**: PTB 22.6 without
  `concurrent_updates` processes updates **sequentially** - handlers of different users
  and repeated button clicks do not execute concurrently. Races on `user_data`, duplicate
  TTS synthesis, concurrent topic toggles are unreachable in the current configuration
  (but "mines" remain - see "Checked", marked items). The only source of concurrency in
  bot layer is the background lesson-wait task.
- **Main finding (F-10-1, MEDIUM)**: in lesson path, failed LLM feedback call drops the
  whole active session (`_drop_inconsistent_session`), while review path has a local
  fallback. Transient provider error = reset lesson.
- **S01/S08 handoff on /reset closed with finding (F-10-2)**: `/reset` does not cancel
  lesson-wait task -> it deterministically resurrects deleted DB file (concretization of
  F-01-5); user's TTS cache is not cleared at all (`clear_user_cache` called only by
  tests) - outside /reset text promises, separate product question.
- Lesson-wait task (section 16) is implemented carefully: dedupe by `session_id`,
  cancellation on stop/double start/inconsistency, self-termination by activity check
  <=1 s and on application stopping; no timeout for waiting for a card is intentional
  (bounded by session activity). Double /lesson does not create two tasks.
- Snapshot/restore `active_session_state` is robust: bad/incompatible payload is cleared
  with warning; `reconcile_active_state` removes missing shared cards from review queue
  and current unit (locked by tests).
- Durable write order on unit completion is correct:
  `save_card -> set_topic_card_cursor -> mark_card_presented` - crash between steps
  repeats same card (idempotent), no loss; two users racing on `mark_card_presented` is
  idempotent.
- SM-2 (`srs.py`) - classic formula, floor 1.3, reset on failure, due selection boundary
  `next_review <= today` inclusive; ISO comparison correct. /review window semantics by
  `created_at` remain under F-01-6 (S01).
- In production bot paths there is **no message chunking**: `TelegramMessageSink` (naive
  split at 4096) is dead, everything is sent directly through `bot.send_message` (see
  F-10-4).

## Findings

### F-10-1: LLM-feedback failure in lesson path drops active session - review path has fallback, lesson does not [MEDIUM] [confidence: high]
- Where: `src/yki/core/session.py:195-219` (`evaluate_answer`, lesson branch - bare
  `await self._llm.generate(...)`) versus `:470-488` (`_evaluate_review_answer` -
  try/except -> `_review_incorrect_feedback`); caught in
  `src/yki/bot/conversation.py:697-705` -> `_drop_inconsistent_session`.
- What happens: an inexact learner answer in lesson requires LLM feedback (online
  transport). If call fails (S03 retries exhausted on transient provider error),
  exception reaches `answer_handler` -> session forcibly finishes with message that the
  session became inconsistent, durable payload is cleared.
- What should happen: like review path - local fallback feedback ("There is an error..."
  + correct_answer) or "try again" message while preserving session. Session is not
  inconsistent - external call failed.
- Reproduction scenario: lesson -> inexact answer -> LLM API unavailable
  (timeouts/5xx until retries exhausted).
- Impact: one-off lesson reset for all active users during provider failure; recovery is
  new /lesson (cursor not advanced, same card returns; session counters saved via
  `finish_session`). UX degradation without data loss.
- Fix plan: wrap LLM call in `evaluate_answer` following `_evaluate_review_answer`: on
  exception return fallback `FeedbackOutput(is_correct=False, correction=correct_answer,
  ...)` (or neutral "could not check, try again" without penalty). Test: fake LLM raises
  -> session lives, durable payload not cleared.
- Fixed: 9923157 (FS10)

### F-10-2: `/reset` does not cancel lesson-wait task (deterministic deleted-DB resurrection); user TTS cache is not cleared (product question) [LOW] [confidence: high]
- Where: `src/yki/bot/handlers.py:710-738` (`reset_callback`):
  `_clear_runtime_session_state` (:705) clears only `orchestrator`/`session_state`, not
  `_lesson_wait_task`; `tts.clear_user_cache` (audio/tts.py:91) is not called anywhere in
  src/. Task: `conversation.py:984-999` (`_active_session_matches` ->
  `db_manager.get_db(user_id)`).
- What happens: if user waits for a card (wait task active) and runs `/reset`, then:
  (a) on next tick (<=1 s) task calls `get_db(user_id)`, recreating the just deleted DB
  file with empty schema - this makes F-01-5 race (S01) deterministic: "fully deleted"
  user returns to `list_user_ids()` forever; (b) `activate_next_unpresented_card` access
  to closed connection can crash task with exception in log; (c) personal audio files in
  TTS cache (`tts_cache/<user_id>/...`) survive reset - no contract violation here
  (confirmation text promises to delete SQLite DB and listed data, but not audio cache),
  but privacy-wise "delete personal DB" with surviving personal audio deserves product
  decision; (d) PTB conversation remains in AWAITING_ANSWER (safe outcome: next message
  gently ends it through failed hydration).
- Impact: garbage empty DB file + extra sync-cycle iteration forever (see F-01-5); fate
  of TTS audio on reset is open product/privacy question, not defect.
- Fix plan: in `reset_callback` before `delete_user`, call
  `_cancel_pending_lesson_wait_task(context)` (import from conversation); optionally end
  conversation with `ConversationHandler.END`. For TTS, make product decision and either
  call `tts.clear_user_cache(user_id)` or mention audio cache explicitly in confirmation
  text. Test: reset with active wait task -> DB file not recreated, task cancelled.
- Fixed: 9923157 (FS10)

### F-10-3: Bot layer does not call `complete_unit(was_correct=False)` for mixed review - SRS penalty lost despite locked orchestrator contract [LOW] [confidence: high]
- Where: `src/yki/bot/conversation.py:655-696` (lesson branch `answer_handler`:
  `complete_unit` called only when `feedback.is_correct`); contract -
  `src/yki/core/session.py:251-266` (mixed-review branch `was_correct=False`:
  quality=1 -> reset repetitions, card remains in queue), locked by
  `test_session_mixed_review_incorrect_keeps_card_in_queue`
  (test_session_orchestrator_integration.py:504).
- What happens: in pure /review, wrong answer penalizes the card
  (`conversation.py:635`: `complete_unit(state, was_correct=False)` -> quality=1).
  In mixed review inside lesson (`current_unit_is_review=True`), wrong answer only
  redisplays prompt; `complete_unit(False)` is never called - orchestrator branch
  specifically written and tested is dead in production. Card answered wrong N times and
  then right gets quality=4 as if recalled perfectly: interval grows, repetitions do not
  reset.
- What should happen: unified SRS semantics - wrong answer on a review card (in any flow)
  gives quality=1 before redisplay.
- Impact: inflated review intervals for cards failed in mixed review; distorted SRS
  schedule. Invisible to user, accumulates.
- Fix plan: in lesson branch `answer_handler`, when
  `state.current_unit_is_review and not feedback.is_correct`, call
  `complete_unit(state, was_correct=False)` (card remains in queue - this is the
  contract) and decide UX: redisplay same card or next unit. Test: bot-level analogue of
  locked integration test.
- Fixed: 9923157 (FS10)

### F-10-4: Rendering durable card can fail without exit: LLM content without `html.escape` and no chunking >4096 [LOW] [confidence: high (mechanics); probability low]
- Where: `src/yki/core/message_formatter.py` (all methods insert
  `dialogue_fi/grammar_note/exercise_prompt/...` into HTML messages raw);
  sending - `conversation.py:441-460`; entry path without handler:
  `_generate_and_show_unit:391` -> `_show_unit` OUTSIDE try (try ends at
  `generate_unit`, :374-389); chunking: `adapters/telegram.py:29-44`
  (`TelegramMessageSink`) is not used by any production caller - messages >4096 chars are
  not split at all.
- What happens: shared-pool card containing `<`+letter (HTML-like tag) or overlong
  content drops `send_message` BadRequest. Then two paths: (a) in `answer_handler`,
  exception caught -> session dropped; next /lesson activates SAME card (cursor not
  advanced) -> new drop - topic blocked until card deletion; (b) in entry path (/lesson)
  and wait task, exception goes to PTB error handler / done callback - user receives
  neither card nor error message.
- What should happen: content escaped with `html.escape` on insertion (as already done
  for topic/category names in handlers.py), length limited or chunked with entity
  awareness.
- Reproduction scenario: LLM generation with "<" in dialogue (rare, but durable); card
  enters pool after passing quality gate (HTML symbols not checked there).
- Impact: stable topic block for all its users by one "poisoned" card; fixed by
  `--delete-shared-card`.
- Fix plan: `html.escape()` all unit fields in message_formatter; optionally check
  HTML-safety/length in prefetch quality gate (pass idea to S11 consolidation). Test:
  card with `<b>`-like text renders as literal.
- Fixed: 9923157 (FS10)

### F-10-5: After bot restart `/stop_lesson`/`/cancel` answer "Unknown command" despite live DB session [LOW] [confidence: high]
- Where: `src/yki/bot/app.py:309-316` (registration order) +
  `conversation.py:762-773` (commands only in conversation fallbacks).
- What happens: after restart, in-memory ConversationHandler state is empty;
  /stop_lesson is not an entry point -> conversation update not accepted -> command
  falls through to `unknown_command_handler` -> "Unknown command: /stop_lesson". Durable
  session is live and will be restored by next /lesson. Workarounds: inline button "End
  lesson" (recovery handler :312 works) or /lesson -> /stop_lesson.
- Fix plan: register standalone `CommandHandler("stop_lesson", stop_lesson_handler)`
  (and `cancel`) AFTER conversation (like recovery handlers :311-313) - inside
  conversation fallbacks catch them, outside standalone handles. Test: restart with
  active DB session -> /stop_lesson ends it.
- Fixed: 9923157 (FS10)

### F-10-6: Bot-layer dead code [LOW] [confidence: high]
- `conversation.py:42` - state `UNIT_DISPLAY` declared, not used in conversation;
  `middleware.py:51-80` - `make_allowlist_check` has no callers;
  `adapters/telegram.py` - `TelegramMessageSink` (and only production chunking
  implementation) unused in production (only `FakeMessageSink` in tests);
  `core/models.py:80-94` - dataclass `LearningUnit` unused anywhere (runtime model is
  `LearningUnitOutput` from llm/schemas).
- Plan: dead-code package in S11 (with F-09-1, F-09-4, F-04-6, F-07-3); decide chunking
  fate together with F-10-4.
- Fixed: 3d5c6e4 (FS13)

## Checked - no issues found

- **Conversation map**: only working state AWAITING_ANSWER with tts/stop callbacks and
  text handler; entry/fallback cover all start commands; no lost states. Global commands
  (/stats, /mode, /topics, /reset, /help) registered BEFORE conversation and work during
  lesson without touching its state.
- **Recovery handlers after restart** (app.py:311-313): answers/buttons work through
  stateless rehydration (`_hydrate_active_session` + restore from DB); no double
  handling (within group 0, update takes first matching handler).
- **Lesson-wait task**: dedupe by session_id; `_cancel_pending_lesson_wait_task` on stop
  button, /stop_lesson, drop, new start; activity-check every 1 s stops task on
  session change/finish; `_application_is_stopping` exits on shutdown; progress message
  and animation cleaned in finally (GeneratorExit path handled intentionally, :1022-1036);
  done callback removes keys and logs exceptions. Exception in task (for example DB
  busy) -> task dies with log, next user message recreates it - self-recovery.
- **Sequential update processing (PTB 22.6, concurrent_updates off)**: concurrent
  mutations of `user_data`, duplicate TTS synthesis (race on same `.tmp`, tts.py:86-88),
  parallel topic toggles are unreachable. Mine: enabling `concurrent_updates` would make
  TTS tmp-file race real (two writers need unique suffix), as well as user_data races.
- **Snapshot/restore**: `restore_active_session` catches any parsing failure ->
  `clear_active_session_payload` + clean start (incompatible payload after code update
  covered); `reconcile_active_state` removes deleted/missing shared cards from review
  queue, current unit, and review card with `review_index` recalculation; locked by
  `test_review_unit_is_persisted_for_restart_restore` and reconcile tests.
  `_active_session_matches` compares session_id from payload.
- **Cursor/is_presented**: cursor advances only in `complete_unit` of successful unit,
  order `save_card -> set_topic_card_cursor -> mark_card_presented`; crash between steps
  -> repeat card (idempotent: existing progress_card found by shared_card_id);
  `get_next_card_after` filters soft-deleted and uses strictly id after cursor;
  `mark_card_presented` global and idempotent (locked by
  `test_lesson_card_stays_unpresented_until_success`,
  `test_complete_unit_marks_card_presented`). Incorrect lesson answer intentionally does
  not complete unit (`test_complete_unit_incorrect_is_ignored`).
- **SM-2**: formula matches canon (EF update, floor 1.3, failure -> reset repetitions +
  interval 0 + repeat today; intervals 1/6/round(i x EF)); `get_due_cards` boundary
  `next_review <= today` (today inclusive), ISO strings compare correctly. Quality in
  production only 1/4.
- **`evaluate_answer`**: normalized exact-match shortcut before LLM; feedback uses
  `LLM_TRANSPORT_ONLINE` (not batch - no minute-long wait in lesson).
- **`generate_unit` gate**: `should_generate_review_unit` and condition inside
  `generate_unit` identical and checked on adjacent awaits (double reconcile :319/:174)
  - drift requires concurrent card deletion in sub-millisecond window;
  `RuntimeError("prefetch-only")` locked by `test_generate_unit_raises_for_lesson`.
  Fragile, but unreachable.
- **Review completion**: queue exhaustion handled both before generation (restored
  session) and after correct answer; `_drop_inconsistent_session` clears wait task,
  durable payload, and user_data under suppress.
- **middleware**: every registered handler starts with `ensure_user_allowed`;
  callback_query answers with alert; voice/other update types have no handlers
  (ignored). No allowlist degradation.
- **Shutdown** (`app.py:120-135`, `__main__.py:260-274`): stop_signals
  (SIGINT/TERM/ABRT) -> PTB stop -> post_shutdown: prefetch.close() first, then
  llm/tts/korp, trace_sink, shared_pool, db_manager last - order correct (confirms S08);
  every close under try/except. Error handler logs everything with trace, suppresses only
  NetworkError and two known shutdown RuntimeError messages.
- **TTS**: atomic cache write (tmp -> replace), key includes
  model/voice/speed/mode/content; `_synthesize` checks response type; per-user
  directories. Confirmed by `test_tts_service.py`.
- **keyboards/topics flow**: pagination robust to out-of-range; all done/back branches
  require selected mode. Note mine: after bot restart, clicks on an OLD topic keyboard
  mutate empty `selected` without screen update (current_category lost), and "Done"
  overwrites saved topic set with just-clicked values - requires explicit user actions,
  counter in answer makes it visible; goes away if restoring `selected` from DB in
  `topics_callback`.
- **`__main__.py`**: CLI branches close repo in finally; argv parser correct;
  `--cleanup-gcs` runs synchronously before bot start. Operational note for S11: command
  deletes ALL bucket blobs, including input/output of live Vertex jobs from another
  process - conflicts with no-orphaned-batches invariant under multi-process use.

## Passed to other sessions

- **S11 (dead-code package)**: F-10-6 (+F-09-1, F-09-4, F-04-6, F-07-3).
- **S11 (consolidation)**: idea of preventive HTML-safety/length check for content in
  prefetch quality gate (closes F-10-4 from pool side); `--cleanup-gcs` versus
  no-orphaned-batches (link with S04/S08).
- **S11 (section 19 timeout sweep)**: lesson-wait loop without upper timeout -
  intentional design (bounded by activity check), compare with Timeout Inventory;
  `GET_UPDATES_*`/`BOT_REQUEST_*` constants in app.py - include in general checklist.
- **S11**: mines "if concurrent_updates is enabled" (TTS tmp collision, user_data races)
  - record in final report as re-audit conditions.

## Not covered

- SQL layer `repo.py`/`shared_pool_repo.py` deeply - covered by S01 (here only targeted
  check of four methods from checklist).
- Quality of message/prompt text - out of audit scope.
