# Stage 7. Live Tests for TTS and Telegram Callback

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-30.

Tests were not run. The review was performed by reading contracts, live tests, fixtures, production TTS/callback path code, and offline anchors.

Reviewed:

- `LIVE_TEST_CONTRACT.md`: `LT3`, `LT11`, `LT37`;
- `LEARNER_FLOW_CONTRACT.md`: `LF11`, `LF16`, `LF18`, `LF42`, `LF46`;
- `LLM_CONTENT_CONTRACT.md`: `LC9`;
- `STORAGE_CONTRACT.md`: `S11`, `S14`, `S15`;
- `tests/live/test_tts_openai_live.py`;
- `tests/live/conftest.py`;
- production paths:
  `src/yki/audio/tts.py`,
  `src/yki/bot/conversation.py`,
  `src/yki/bot/app.py`,
  `src/yki/bot/handlers.py`,
  `src/yki/bot/middleware.py`,
  `src/yki/db/repo.py`,
  `src/yki/db/manager.py`,
  `src/yki/core/session.py`;
- offline anchors:
  `tests/unit/test_tts_service.py`,
  `tests/unit/test_middleware_allowlist.py`,
  `tests/integration/test_bot_conversation_integration.py`,
  `tests/integration/test_bot_commands_integration.py`,
  `tests/integration/test_db_user_repo_integration.py`;
- installed `python-telegram-bot` boundary:
  `.venv/lib/python3.13/site-packages/telegram/_bot.py`,
  `.venv/lib/python3.13/site-packages/telegram/_files/inputfile.py`.

## Findings

### Medium/High Importance. Callback live test does not verify external Telegram voice boundary

`test_live_session_tts_callback_sends_voice` calls the real `OpenAITTSService`, but `context.bot.send_voice` is fully mocked (`tests/live/test_tts_openai_live.py:186-195`). Therefore, the test only proves that the callback passed bytes to the mock, not that the Telegram Bot API accepts this payload as a voice message.

Production code sends raw bytes without a `filename`:

- TTS service requests `response_format="mp3"`
  (`src/yki/audio/tts.py:100-108`);
- callback calls `send_voice(chat_id=chat_id, voice=audio)`
  (`src/yki/bot/conversation.py:593`);
- installed PTB accepts `bytes` for `send_voice`, but when creating an `InputFile` from bytes without a `filename`, it sets a generic MIME/filename
  (`telegram/_files/inputfile.py:103-123`).

This does not prove a current product bug: PTB docs for `send_voice` mention MP3 as an allowed format (`telegram/_bot.py:2696-2721`). But live acceptance currently does not catch drift at the boundary "OpenAI audio bytes -> PTB multipart -> Telegram server -> voice rendering". If this boundary is important as live acceptance, a separate Telegram-facing test with a real bot token/chat or a cheaper offline test that at least fixes PTB upload metadata/filename is needed. If the Telegram server is intentionally not touched, the live test name/description should be narrowed to callback handler + real OpenAI TTS, not real Telegram delivery.

### Medium Importance. Cache warm-up in callback test warms up the wrong key

The comment says: "Warm up cache with real API call"
(`tests/live/test_tts_openai_live.py:153`). In fact, it warms up the key for
`content_fi="Mita kuuluu?"` (`tests/live/test_tts_openai_live.py:154-159`).

The callback builds content differently:

- `_tts_content_from_unit()` normalizes dialogue and adds the target phrase if it is not in the dialogue (`src/yki/bot/conversation.py:902-909`);
- the test unit contains `dialogue_fi="A: Hei\nB: Hei"` and `target_phrase_fi="Mita kuuluu?"` (`tests/live/test_tts_openai_live.py:174-183`);
- the real callback key becomes approximately `Hei\nHei\n\nMita kuuluu?`, not just `Mita kuuluu?`.

Result: the live test likely makes two OpenAI TTS calls, although it looks like a cache-hit callback test. It does not verify that the callback can send an already cached file and wastes an extra OpenAI call. This diverges from the declared cache behavior coverage and from `LF46`, where the cache key depends on the full Finnish card block content.

### Medium Importance. Recovery-handler path after restart is not covered

`create_application()` registers `session_tts_callback` outside the main conversation handler as a recovery handler after restart (`src/yki/bot/app.py:309-313`). The callback itself supports restore: if `context.user_data` is empty, `_hydrate_active_session()` creates an orchestrator and reads persisted `active_session_state` (`src/yki/bot/conversation.py:254-278`, `src/yki/core/session.py:152-170`).

The live callback test bypasses this branch:

- manually puts `orchestrator` and `session_state` into `context.user_data` (`tests/live/test_tts_openai_live.py:170-185`);
- does not save active session payload in per-user DB;
- `_hydrate_active_session()` returns in-memory state at lines `src/yki/bot/conversation.py:260-263`;
- persisted `active_session_state` and reconciliation from `S14` do not participate.

The offline suite also does not contain a separate `session_tts_callback` restore test: there is a happy path, persisted speed, no active unit warning, and stripping speaker labels (`tests/integration/test_bot_conversation_integration.py:1357-1468`), but no case "after restart user_data is empty, payload restored, TTS sent". Therefore, recovery registration for TTS is currently declared by runtime code but not covered by live or offline tests.

### Low/Medium Importance. Live cache isolation covers only `mode`

`LF46` defines the cache path as scoped by user, mode, speed, content hash. `OpenAITTSService` actually builds the path:
`<cache_dir>/<user_id>/<mode>/<speed>/<hash>.mp3`
(`src/yki/audio/tts.py:114-127`).

Live tests check:

- miss/hit for one `user_id`, `Mode.YKI`, `TTSSpeed.NORMAL`
  (`tests/live/test_tts_openai_live.py:48-86`);
- isolation of `Mode.YKI` vs `Mode.REAL_LIFE`
  (`tests/live/test_tts_openai_live.py:89-134`).

They do not check live-provider behavior for:

- `TTSSpeed.SLOW` and `TTSSpeed.FAST`;
- isolation of two `user_id`s;
- different content hashes for one user/mode/speed;
- persisted `tts_speed=fast` in live callback path.

Offline unit/integration tests cover most of this matrix: speed isolation, user cache deletion, empty input, atomic write (`tests/unit/test_tts_service.py:96-198`) and persisted speed callback (`tests/integration/test_bot_conversation_integration.py:1393-1421`). Therefore, this does not necessarily have to become live coverage, but the current live test name "cache isolation" is broader than the actual check.

### Low/Medium Importance. Happy-path callback assertions are weaker than callback behavior

In `session_tts_callback` there are several user-visible branches:

- allowlist deny via `ensure_user_allowed()`
  (`src/yki/bot/conversation.py:532-535`);
- no active/current unit warning (`src/yki/bot/conversation.py:542-555`);
- missing TTS service warning (`src/yki/bot/conversation.py:557-564`);
- provider/cache failure warning (`src/yki/bot/conversation.py:572-591`);
- successful `send_voice` (`src/yki/bot/conversation.py:593`).

The live test covers only the successful branch with an allowed user. Even inside the happy path it does not check:

- that `query.answer("Preparing audio...")` was called;
- that warning/error `send_message` was not sent;
- that the callback used persisted `tts_speed`;
- that content before TTS stripped speaker labels;
- that after the callback the expected cache file for the normalized card block appeared.

Offline tests cover part of this (`tts_speed`, no active unit, speaker label stripping), but the live callback test remains a smoke-level check of real OpenAI bytes + mocked Telegram call.

### Low Importance. Header command in live file diverges from full acceptance runbook

The file docstring suggests running:
`YKI_LLM_PROVIDER=openai YKI_OPENAI_API_KEY=... pytest tests/live/test_tts_openai_live.py`
(`tests/live/test_tts_openai_live.py:1-6`). This is acceptable for an isolated OpenAI-only TTS run, but full live acceptance per `LIVE_TEST_CONTRACT.md` and `AGENTS.md` is usually run with `YKI_LLM_PROVIDER=google` and separately exported `YKI_OPENAI_API_KEY` (`LT11`).

The tests themselves do not require `YKI_LLM_PROVIDER=openai`: the fixture `live_openai_api_key` reads the key from `live_settings` regardless of provider (`tests/live/conftest.py:788-792`), and TTS is always OpenAI per `LC9`. Therefore, the docstring may direct the agent to a non-canonical provider selection for full-suite thinking, although a separate file-only run is not broken.

## What the tests actually cover

`test_live_tts_cache_miss_then_hit_uses_cached_file` proves:

- OpenAI TTS endpoint accepts current `tts_model`, `voice`, `instructions`, `response_format="mp3"`, and `speed=1.0`;
- the first call returns bytes and saves one `.mp3` in `<tmp>/<user_id>/yki/normal/`;
- the second call with the same content reads the same file: bytes are equal, `mtime` does not change.

`test_live_tts_cache_isolated_by_mode` proves:

- the same Finnish content for one user/speed creates separate cache files under `yki/normal` and `real_life/normal`;
- both mode-specific real OpenAI TTS calls return non-trivial bytes.

`test_live_session_tts_callback_sends_voice` proves:

- allowlisted callback path calls `session_tts_callback`;
- callback can get default `tts_speed` from fresh per-user DB;
- real `OpenAITTSService` returns bytes for content derived from current `SessionState`;
- callback passes bytes to mocked `context.bot.send_voice`;
- callback returns `AWAITING_ANSWER`.

## Where it diverges from runtime flow

- Production creates TTS service via `create_application()` with `settings.tts_cache_dir` and real `Application.bot` (`src/yki/bot/app.py:238-252`); live test manually creates service and mock context.
- Production callback comes through PTB `CallbackQueryHandler`; live test calls coroutine directly with `MagicMock` update/context.
- Production recovery handler can restore active session from SQLite after restart; live test always uses preloaded `context.user_data`.
- Production Telegram layer performs multipart upload to Bot API; live test stops at `AsyncMock.send_voice`.
- `/tts_speed` UI and `tts_speed_callback` are not in live path; persisted speed is covered offline.
- `/reset` deletion of per-user TTS cache (`LF18`, `S15`) is not in live TTS acceptance; it is covered by fake-service integration and unit cache deletion tests.

## Questions before changes

- Do we want a live test with real Telegram Bot API for TTS voice delivery at all, or is it too expensive/fragile and should remain an offline PTB/request-level check?
- If the Telegram layer remains mocked, should we rename the live callback test so it does not look like proof of real voice delivery?
- Should the live callback test check the cache-hit path? If yes, warm-up should be done with the same normalized card block that `_tts_content_from_unit()` builds.
- Is live coverage of `TTSSpeed.SLOW`/`FAST` needed, or are offline assertions on speed mapping and persisted setting sufficient?
- Do we keep the cache file extension/contract `.mp3` and `send_voice`, or do we need to separately decide the format/filename/MIME boundary for Telegram uploads?
- Should we add an offline restore test specifically for `session_tts_callback` after restart, since the handler is registered as a recovery handler?

## Preliminary plan for changes

Minimal safe set without changing product behavior:

- fix callback live warm-up: warm up the exact output of `_tts_content_from_unit(unit)` or remove misleading comment;
- after callback assert that cache file is created for normalized card block and warning `send_message` was not called;
- add offline integration test: empty `context.user_data`, persisted `active_session_state`, callback restores session and calls fake TTS;
- add cheap offline guard for Telegram upload boundary: bytes + filename or chosen `send_audio`/`send_voice` contract, without real Telegram API;
- narrow docstring/test wording to "real OpenAI TTS + mocked Telegram callback" if real Telegram delivery is not planned to be tested live;
- leave speed/user isolation live-free if stage 8 decides it is cheaper and more reliable to cover with unit/integration tests.
