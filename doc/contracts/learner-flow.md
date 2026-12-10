# Learner Flow Contract

This document defines the user-visible Telegram/session behavior of the YKI bot.
It is a contract because it is the external behavior seen by the learner and the
boundary that binds session orchestration, SRS, stable shared inventory, TTS, and
Telegram UI handlers.

---

## Key Concepts

**User-pull only**: the bot must not send unsolicited lessons. It responds to
incoming user commands/callbacks and to background waiter tasks created by an
active learner session.

**Stable-item lessons**: `/lesson` runs one deterministic scheduler over
per-user lemma/form progress and shared ready inventory. Shared IDs are identity,
not curriculum position; content is supplied in the background, never generated
by foreground Telegram handlers.

**Explicit learning mode**: no default mode is assumed for a fresh/reset user DB.
The learner must choose `yki` or `real_life`.

---

## 1. Product Scope

- `LF1`: The target learner is a Russian-speaking Finnish learner from A0 toward
  functional everyday Finnish and/or YKI exam preparation.

- `LF2`: Two modes are supported: `yki` for practical contemporary standard
  Finnish and YKI preparation, and `real_life` for context-appropriate
  contemporary everyday Finnish. The latter may use common spoken variants
  when the concrete situation and mandatory target form support them; it is not
  a blanket instruction to make every unit colloquial.

- `LF3`: All learner-facing bot UI is Russian. Finnish appears only in learning
  stimuli, examples, dialogues, target phrases, form labels, answers, and
  exercises.

- `LF4`: Words are not presented as naked lists. Learning content is embedded in
  mini-dialogues with Russian translations.

## 2. Learning Unit Shape

- `LF5`: Every lesson card follows the five-phase teaching model:
  INPUT, optionally visible NOTICING under `LF7`, RETRIEVAL, FEEDBACK, SPACING.

- `LF6`: INPUT is a 2-3 turn mini-dialogue, with the target phrase appearing
  naturally up to two times, plus Russian translation. Every Finnish and
  Russian turn is one line in the exact form `— <utterance>`. The dash remains
  as the visual turn marker, while `A:`/`B:`, names, and speaker roles are
  omitted because alternation is clear from line order.

- `LF7`: NOTICING is controlled by the learner's durable grammar-note level:
  `off`, `standard`, or `advanced`. Fresh/reset users default to `standard`.
  `off` omits the NOTICING message completely. `standard` displays the compact
  lemma/KPT field; `advanced` displays the separate lexical/usage field. The
  command `/grammar_notes` changes this preference without changing card,
  scheduler, SRS, generation, or TTS identity. The exact generated field
  contracts are defined by `LC10`.

- `LF8`: RETRIEVAL is one of `fill_blank`, `rewrite`, or `answer`.

- `LF9`: FEEDBACK is minimal. Incorrect answers receive only the correction
  needed for the task scope and an immediate retry.

- `LF10`: SPACING creates or updates local SRS progress using SM-2.

Internal LLM/content constraints for producing this shape are defined in
[LLM content contract](llm-content.md).

## 3. Commands and Entry Points

- `LF11`: `/start` performs onboarding and allowlist checks.

- `LF11a`: `YKI_ALLOWED_USER_IDS` and `YKI_UNTRUSTED_USER_IDS` are independent
  access lists; a match in either list grants access, so a restricted learner
  need not also appear in the trusted list. Both accept positive numeric
  Telegram user IDs and quoted `@username` selectors. ID matching is exact;
  username matching uses the current `effective_user.username`
  case-insensitively. If any selector matches the untrusted list, restricted
  behavior wins even when another selector matches the trusted list. Numeric IDs
  are the preferred durable identity because usernames can be changed or
  reassigned. Each access check durably records the normalized current username
  (including an explicit no-username observation), whether access is allowed,
  and whether the generation quota applies.
  Before startup supply reconciliation, existing databases are reclassified
  from numeric selectors plus that last-observed username. A database with no
  prior username observation remains restricted when an untrusted username
  selector could overlap its trusted numeric ID, until a new Telegram update
  resolves the identity. A denied formerly known user is persisted as denied
  with the restrictive quota flag, without creating databases for unknown
  denied traffic. Its generation outbox is not forwarded, its central requester
  sources are withdrawn, and any already-running waiter stops before further
  polling, reservation, or delivery. Process-local `user_data` is waiter
  coordination only: every allowed Telegram update idempotently revalidates the
  durable access flags, so a replaced user DB cannot inherit a stale runtime
  classification.

- `LF12`: `/mode` chooses `yki` or `real_life`. A mode change and pruning of
  topics incompatible with that mode commit as one per-user settings update.

- `LF13`: `/topics` lets the learner select categories and topics.

- `LF13a`: Topic callbacks re-read the persisted current mode and rebuild the
  compatible catalog view. Stale runtime state, stale buttons from a previous
  mode, and forged/unknown topic IDs cannot persist a topic unavailable in the
  current mode; lost process-local selection state is rehydrated from storage.

- `LF14`: `/lesson` is the primary learner-facing lesson command.
  `/session` and `/learn` remain accepted compatibility aliases but are not shown
  in Telegram's visible command menu.

- `LF15`: Review entrypoints are `/review`, `/review_day`, `/review_week`,
  `/review_month`, and `/review_all`. `/review` and `/review_day` both select
  cards created today; week/month/all widen the creation window. Within the
  selected window, due and more-overdue cards receive priority, but not-yet-due
  cards remain eligible.

- `LF16`: `/tts_speed` controls card audio speed. `session:tts` synthesizes the
  full Finnish card block, not just a single word.

- `LF16a`: `/grammar_notes` presents `off`, `standard`, and `advanced` as an
  inline choice and persists the selected value per user. Unknown callback data
  is rejected, and missing or invalid persisted text resolves safely to the
  default `standard` level.

- `LF17`: `/stop_lesson` or the card action `session:stop` stops the current
  session. `/cancel` remains a compatibility alias.

- `LF17a`: Plain learner text outside an active or recoverable lesson receives
  a Russian command hint naming `/start`, `/lesson`, and `/help`; it is not
  silently discarded or sent to an LLM.

- `LF18`: `/reset` requires confirmation, cancels the active waiter, withdraws
  that learner's opaque central demand sources immediately (without the normal
  absent-source lease grace), and only then deletes the per-user DB while
  holding the same exclusion used by full managed-user reconciliation. It then
  deletes the per-user TTS cache subtree. Shared inventory and other
  learners remain intact. A concurrent supply shutdown fails the withdrawal
  closed, so the user DB is not deleted under a false success; service
  reconciliation cannot reactivate a source between withdrawal and user-file
  deletion. Once withdrawal and user-file
  deletion succeed, failure of the redundant immediate reconciliation attempt
  does not turn the completed reset into a handler failure; periodic
  reconciliation remains the convergence path. After the user DB is gone, the
  handler deletes that learner's feedback-attempt audit rows backed by durable
  archival evidence and, while Codex is the active provider, retries archival
  for any Codex thread not already archived by its normal attempt finalizer. If
  another provider is active, unfinished Codex rows remain as retry handles and
  are reported as partial cleanup instead of being silently deleted. Provider
  cleanup never touches shared-content attempts or another learner's rows.
  Append-only raw LLM traces remain under
  the observability retention boundary and are not presented to the learner as
  deleted by `/reset`. If Codex archival/audit deletion or the independent
  TTS-cache deletion is incomplete, the response names each partial cleanup and
  permits an idempotent `/reset` retry; the already-completed personal DB
  deletion is not rolled back.

- `LF18a`: `/stats` reports lemmas started, forms introduced, acquired and
  stable forms, forms currently due, and the existing session/completion totals.
  These values are derived from per-user lemma/form state, not shared inventory.

## 4. Lesson Session Behavior

- `LF19`: On lesson start or restore, the learner sees the selected topic name
  and CEFR level before the card.

- `LF20`: If multiple topics are saved, `/lesson` selects one randomly per start
  (`secrets.choice(topics)`), not always the first stored topic.

- `LF21`: `/lesson` obtains the next stable learning item from the unified
  scheduler for the active learning pair. Selection is controlled by pair lemma
  rank, pending form state, review due time, and the pinned decision; never by
  shared insertion ID order.

- `LF22`: Foreground lesson generation is forbidden. If no allowed candidate is
  ready, the scheduler durably records exact rank/item supply demand, Telegram
  returns promptly, and a per-session background waiter polls shared inventory.

- `LF22a`: For a learner matched by `YKI_UNTRUSTED_USER_IDS`, completion-driven
  proactive anchor high-watermark emission stays suppressed. Selected-pair
  activation is suppressed until that pair has any admitted trigger, and each
  disclosed-form demand additionally requires matching admitted pair/item
  evidence. An admitted unavailable-anchor trigger itself advances the exact
  requested rank. Only an actual scheduler encounter
  with unavailable novel content may push supply and create a per-user
  `generation_trigger_events` row for each distinct session/demand. The rolling
  quota is global for that learner across topic and mode: while N admitted
  events remain strictly
  inside the preceding 24 hours, the next distinct session/demand trigger is
  rejected. N is `YKI_UNTRUSTED_GENERATION_LIMIT_24H` and defaults to 5. Replay
  of an already-admitted stable demand in the same session is idempotent and
  does not spend another quota slot, including delivery retry after that session
  has closed. A new trigger can be admitted only while its referenced session
  remains open.

- `LF22b`: A restricted learner at the generation limit may still receive any
  already-ready shared candidate, and explicit review remains fully available.
  Repair demand for a previously presented/reserved item is also exempt and may
  dispatch as item-scoped demand while its pair is inactive; it must not enable
  proactive anchor or metadata supply for that pair. On each rejected novel
  trigger Telegram explains in Russian that generation is limited and gives the
  remaining time until enough in-window events expire for the active count to
  become lower than the current N. This remains exact if an operator lowers N
  while more than N events are still active. A failed Telegram send does not
  mark that trigger as notified, so the notice remains retryable. If no ready
  candidate and no admitted/exempt demand remain, the current empty lesson is
  finished instead of starting a waiter that cannot advance.

- `LF23`: The waiter sends one progress message, animates it in the background,
  and delivers a unit asynchronously only while the original session remains
  current and the latest middleware decision still grants access. A denied
  identity stops before another readiness poll, reservation, or Telegram
  delivery. Multi-chunk/multi-phase delivery rechecks after every sent chunk;
  access loss stops remaining chunks and leaves presentation unconfirmed. Before
  readiness polling and again before reservation an allowed
  identity aligns its orchestrator with the latest middleware access class, so
  a trusted-to-restricted change cannot reuse a captured trusted instance to
  enqueue new demand. If a newly blocked stable trigger is discovered while a
  ready fallback is delivered, the waiter sends the same limit notice as the
  foreground path; repeated polls in the same hydrated session do not duplicate
  it. An empty blocked waiter finishes instead of polling forever. Waiter polling
  does not reserve duplicate decisions or advance any learner clock. If an
  allowed user's class changes while a waiter is active, the waiter first
  revalidates the durable session and immediately reruns the scheduling
  boundary under the replacement class. This recreates only newly authorized
  demand (or reports the rolling limit) instead of waiting forever after the
  old class's outbox intent is discarded.

- `LF24`: The waiter is cancelled on explicit stop, session replacement, reset,
  inconsistent-session drop, or user DB deletion.

- `LF25`: Shared inventory has no learner presentation flag. A decision is
  reserved before delivery, and only explicit full-presentation confirmation
  creates or updates per-user form state.

- `LF26`: Lesson presentation performs three logical phase sends in
  `standard`/`advanced` and two in `off`: dialogue/translation, the selected
  grammar note unless disabled, and retrieval. Any logical phase may be split
  into multiple Telegram chunks under `LF45`.
  Presentation confirmation happens only after the retrieval send succeeds;
  any partial-send failure leaves the reservation unconfirmed for full replay
  under the learner's currently persisted grammar-note level.

- `LF27`: Lesson flow auto-advances only on a correct answer. Correct lesson
  answers do not receive an extra feedback message.

- `LF28`: Incorrect lesson answers retry the same stable item and do not advance
  completed activity, next-lemma rank, or the session review position.

## 5. Review Behavior

- `LF29`: Review sessions select stable learning items through per-user form SRS
  progress; replaceable shared content versions never replace that SRS identity.

- `LF30`: Review step asks only the retrieval question. Card details are shown
  only after incorrect answers; review does not add a grammar-note message.

- `LF31`: Review `fill_blank` prompts include the full Russian translation of
  the target phrase as a hint to disambiguate plausible fillers.

- `LF32`: Review incorrect answers retry the same card.

## 6. Answer Evaluation

- `LF33`: Lesson answers use an exact normalized-match fast path before any LLM
  feedback call. This normalization ignores harmless punctuation, whitespace,
  and letter capitalization, but preserves Finnish diacritics, vowel/consonant
  length, hyphens/word boundaries, and inflectional differences.

- `LF34`: Review answers use hybrid evaluation: exact match accepted locally,
  clearly wrong answers rejected locally, ambiguous/near-match answers sent to
  provider-backed `FeedbackOutput`.

- `LF35`: If review feedback fallback fails, the bot returns safe local
  incorrect feedback instead of crashing the session.

## 7. Completion and SRS

- `LF36`: Scheduler input is composed outside database transactions from a
  user-only immutable state read and a separate set-oriented shared-candidate
  hydration. No user transaction spans Telegram or provider/network I/O.

- `LF37`: A monotonic decision is reserved before delivery. Full presentation
  confirmation creates the form SRS row and advances pair novel phase exactly
  once; a crash after send but before confirmation replays display rather than
  creating phantom learner progress. The decision pins an exact usable content
  version; a missing or quarantined pinned version retains learner state,
  demands repair, and waits rather than silently substituting content.

- `LF38`: Review presentation, waiter polling, and state inspection do not
  advance pair novel sequence or the 3:1 phase. Only successful unit completion
  advances global activity sequence.

- `LF39`: Incorrect application and successful application use separate IDs per
  presentation cycle. The first incorrect result applies one penalty and keeps
  the decision active; duplicate incorrect results are no-ops; eventual correct
  completion remains legal and idempotent. A successful anchor completion is
  the only transition that advances the next lemma rank. It emits the monotonic
  anchor high-watermark intent for trusted learners; restricted learners defer
  that intent until an admitted real frontier miss under `LF22a`.

- `LF40`: The repository accepts SM-2 quality bands 0-2 for incorrect and 3-5
  for correct outcomes. The current learner flow applies quality 1 to the first
  incorrect result and quality 4 to eventual success; it does not currently
  assign a separate instant-answer quality 5. Failure resets
  repetitions/interval once per cycle; success grows the schedule and sets a
  timestamped next review. Maturity is derived, never stored as mastered.

- `LF41`: Shared inventory contains no user presentation state. Stable shared
  IDs and insertion order are never a learner's curriculum position; all
  disclosure, SRS, decision replay, and phase clocks are per-user.

## 8. Safety and Formatting

- `LF42`: Structurally inconsistent canonical decision state is auto-dropped and
  the learner is asked to start `/lesson` again. Shared content unavailability
  is not inconsistency: the decision and learner progress are retained while a
  repair demand enters the waiter flow. Telegram/network delivery failures are
  operational failures, not structural corruption: they propagate to the
  application error handler while the exact reserved decision and open session
  remain durable for replay.

- `LF43`: An exhausted restored review session is auto-finished with a summary
  instead of raising.

- `LF44`: Emergency drop first tries `finish_session()`, then clears
  `active_session_state` directly if needed.

- `LF45`: Session messages escape learner/provider-sourced card text before HTML
  rendering and chunk messages longer than Telegram's 4096-character limit.
  `reply_markup` is attached only to the last chunk.

- `LF46`: TTS cache paths are scoped as
  `<tts_cache_dir>/<user_id>/<mode>/<speed>/<hash>.mp3`. The hash is a composite
  identity over the cache-format version, exact TTS-instruction hash, mode,
  model, voice, speed label, provider speed multiplier, response format, and
  full Finnish content. A change to any generation-affecting input therefore
  cannot silently reuse older audio.

## 9. Disclosure and Unified Scheduling

- `LF47`: Form disclosure and scheduling are pure, deterministic functions of
  immutable typed snapshots, an injected current instant, and an immutable
  policy. Candidate order is explicit and never depends on database arrival
  order or unordered Python containers. Every decision includes a stable reason
  code and deterministic tie-break evidence.

- `LF48`: Disclosure follows the catalog's four canonical stages. A refresh may
  open at most one non-empty stage and retain at most one pending next form.
  Normal gates require the approved activity/day spacing and prior-form
  maturity; slow escape gates prevent permanent stalls. A lapse pauses future
  disclosure but never relocks an opened stage, and empty stages are skipped.
  The immutable v1 timing values are:

  | Stage | Within-stage activity/day gap | Minimum lemma age to open | Escape activity/day age |
  |-------|------------------------------:|--------------------------:|------------------------:|
  | core | 3 / 0 | n/a | n/a |
  | common | 8 / 2 | 2 days | 24 / 14 days |
  | secondary | 24 / 7 | 14 days | 80 / 60 days |
  | rare | 60 / 30 | 45 days | 200 / 180 days |

  Opening `common` normally requires every core form to be stable. Opening a
  later stage normally requires its previous stage to have been introduced and
  at least 80% of all prior forms to be consolidated. An escape requires every
  prior form to be acquired; its activity/day ages are measured from the
  lemma's first presentation.

- `LF49`: Scheduler precedence is reserved-decision restore, active incorrect
  retry, introduced-but-unanswered recovery (the ready blocking next-rank
  anchor first, otherwise the oldest ready presentation), the hard-overdue
  review override, and then the session-start review mix. The override is
  active when the earliest due review is at least 7 days overdue; it picks
  the earliest ready due review and retains repair demand for an unavailable
  head item. Likewise, an unavailable higher-priority unanswered item emits
  repair demand but does not hide a later ready unanswered item. Review ordering
  and the session-start pattern are deterministic: backlog 0 uses `N`, 1-5 uses
  `N,N,R`, 6-11 uses `N,R`, and 12 or more uses `N,R,R`.

- `LF50`: Within the novel lane, new-lemma anchors and familiar-lemma forms use
  `NEW, NEW, NEW, FORM`. Missing eligible content or a displaced form phase may
  accrue bounded form debt; one form presentation repays one unit. When a ready
  new lemma exists, the scheduler permits at most one consecutive familiar-form
  choice unless a ready familiar form has reached its hard starvation deadline.
  The consecutive-form guard also does not suppress a ready form when no new
  lemma is ready. Starvation clocks begin at persisted disclosure eligibility,
  but enforcement applies only while the candidate has ready supply; the
  deadline is 8 further pair novel decisions or 7 elapsed days at the next
  scheduling opportunity. Form debt is capped at 8, and the normal consecutive
  familiar-form cap is 1.

- `LF51`: If no candidate is ready, the scheduler returns
  `kind="no_ready_content"` with exact stable pair/item/rank demands for durable
  forwarding. Polling, locked forms, and ordinary review fallback create no
  debt and perform no foreground provider work.

- `LF52`: Product scheduling values are code-level immutable defaults in the
  first release rather than independently configurable environment settings.

## 10. Test Coverage Status

This contract is not a per-point test matrix. Current direct test anchors are:

- command and settings behavior:
  `tests/integration/test_bot_commands_integration.py`,
  `tests/unit/test_config_settings.py`, and
  `tests/unit/test_middleware_allowlist.py`;
- conversation/session behavior:
  `tests/integration/test_bot_conversation_integration.py`;
- stable-item orchestration, reserve/confirm/outcome replay, review mixing,
  waiter demand, restricted-user rolling generation admission, ready/review
  exemptions, restart, quarantine, and content-version repair:
  `tests/integration/test_session_orchestrator_integration.py`;
- SM-2 outcome persistence and replay:
  `tests/integration/test_db_user_repo_integration.py`;
- pure form disclosure and unified scheduling policy:
  `tests/unit/test_form_disclosure.py` and
  `tests/unit/test_learning_scheduler.py`;
- learner-state schema and transactional replay semantics:
  `tests/unit/test_db_migrations.py` and
  `tests/integration/test_db_user_repo_integration.py`;
- Telegram chunking and reply markup placement:
  `tests/unit/test_telegram_chunking.py`;
- TTS cache behavior:
  `tests/unit/test_tts_service.py` and
  `tests/live/test_tts_openai_live.py`;
- unit structural phrase-occurrence checks:
  `tests/unit/test_unit_quality.py`.

Known coverage gaps / indirect coverage:

- `LF1`-`LF4` are product-scope and pedagogy commitments, not directly asserted
  as isolated tests.
- `LF5`-`LF10` are partly covered by schema, quality, prompt, and live prefetch
  tests, but there is no single test that proves the full five-phase teaching
  model for every generated card.
- Telegram menu publication is covered by app wiring tests, but the external
  Telegram client UI cannot be fully verified offline.

## 11. Stop Condition

Learner flow is considered closed by contract if:

- unit and integration tests for bot handlers, conversation flow, session
  orchestration, SRS, Telegram chunking, and TTS are green;
- storage behavior linked from this flow satisfies
  [storage contract](storage.md);
- content generation and feedback behavior satisfy
  [LLM content contract](llm-content.md);
- a new review finding is treated as a valid reopen only if it violates one of
  `LF1`-`LF52` or a linked contract point.
