"""Transactional repository for one learner's canonical v6 database."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Sequence

import aiosqlite

from yki.core.learning_state import (
    ActiveDecision,
    CompletedSessionRecovery,
    DecisionReservation,
    GenerationTrigger,
    GenerationTriggerAdmission,
    LEARNING_STAGE_ORDER,
    OutboxEvent,
    OutcomeApplication,
    SchedulerUserState,
    TelegramAccessState,
    UserFormState,
    UserLearningStats,
    UserLemmaState,
    UserPairState,
)
from yki.core.models import GrammarNoteLevel, Mode, ReviewWindow, TTSSpeed
from yki.db.sqlite_lock import SQLiteOperationLock
from yki.defaults import DEFAULT_MAX_FORM_DEBT

LOGGER = logging.getLogger(__name__)
GENERATION_ADMISSION_EVENT_MARKER = ":admission:"


class UserRepo:
    """Own atomic learner transitions; shared inventory is read separately."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        self._db = db
        # DBManager deliberately reuses one aiosqlite connection per learner.
        # Handlers and background waiters may construct separate repositories
        # over that connection, so transaction serialization must belong to the
        # connection rather than to one short-lived repository instance.
        shared_lock = getattr(db, "_yki_user_repo_op_lock", None)
        if shared_lock is None:
            shared_lock = SQLiteOperationLock(lambda: db)
            setattr(db, "_yki_user_repo_op_lock", shared_lock)
        self._op_lock: SQLiteOperationLock = shared_lock

    # Settings

    async def get_mode(self) -> Mode | None:
        async with self._op_lock:
            row = await self._fetchone("SELECT value FROM settings WHERE key = 'mode'")
        return Mode(str(row[0])) if row is not None else None

    async def set_mode(self, mode: Mode) -> None:
        async with self._op_lock:
            try:
                await self._db.execute(
                    "INSERT INTO settings (key, value) VALUES ('mode', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (mode.value,),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def get_topics(self) -> list[str]:
        async with self._op_lock:
            row = await self._fetchone("SELECT value FROM settings WHERE key = 'topics'")
        payload = json.loads(str(row[0])) if row is not None else []
        return [str(value) for value in payload] if isinstance(payload, list) else []

    async def set_topics(self, topic_ids: list[str]) -> None:
        async with self._op_lock:
            try:
                await self._db.execute(
                    "INSERT INTO settings (key, value) VALUES ('topics', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (self._canonical_json(topic_ids),),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def set_generation_quota_enabled(self, enabled: bool) -> None:
        """Persist an allowed trusted/restricted class for reconciliation helpers."""
        await self.set_telegram_access_flags(
            access_allowed=True,
            generation_quota_enabled=enabled,
        )

    async def set_telegram_access_flags(
        self,
        *,
        access_allowed: bool,
        generation_quota_enabled: bool,
    ) -> None:
        """Persist access and quota flags without inventing username evidence."""
        self._validate_telegram_access_flags(
            access_allowed=access_allowed,
            generation_quota_enabled=generation_quota_enabled,
        )
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                await self._db.executemany(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value "
                    "WHERE settings.value != excluded.value",
                    (
                        ("telegram_access_allowed", "1" if access_allowed else "0"),
                        (
                            "generation_quota_enabled",
                            "1" if generation_quota_enabled else "0",
                        ),
                    ),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def set_telegram_access_state(
        self,
        *,
        access_allowed: bool,
        generation_quota_enabled: bool,
        username: str | None,
    ) -> bool:
        """Atomically persist a classification and the observed normalized handle.

        An empty stored handle means Telegram explicitly reported no username;
        absence of the setting means that no update has been observed yet.
        Returns whether any durable value changed.
        """
        self._validate_telegram_access_flags(
            access_allowed=access_allowed,
            generation_quota_enabled=generation_quota_enabled,
        )
        if username is not None and (
            not username.startswith("@")
            or username != username.casefold()
            or username.strip() != username
        ):
            raise ValueError("Telegram username must be a normalized @handle")
        desired = {
            "telegram_access_allowed": "1" if access_allowed else "0",
            "generation_quota_enabled": "1" if generation_quota_enabled else "0",
            "telegram_username": username or "",
        }
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = await self._fetchall(
                    "SELECT key, value FROM settings "
                    "WHERE key IN ("
                    "'telegram_access_allowed', 'generation_quota_enabled', "
                    "'telegram_username')"
                )
                current = {str(row["key"]): str(row["value"]) for row in rows}
                changed = any(current.get(key) != value for key, value in desired.items())
                if changed:
                    await self._db.executemany(
                        "INSERT INTO settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value "
                        "WHERE settings.value != excluded.value",
                        tuple(desired.items()),
                    )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        return changed

    async def get_telegram_access_state(self) -> TelegramAccessState:
        """Return raw persisted identity evidence without weakening missing-state safety."""
        async with self._op_lock:
            rows = await self._fetchall(
                "SELECT key, value FROM settings "
                "WHERE key IN ("
                "'telegram_access_allowed', 'generation_quota_enabled', "
                "'telegram_username')"
            )
        values = {str(row["key"]): str(row["value"]) for row in rows}
        allowed_value = values.get("telegram_access_allowed")
        quota_value = values.get("generation_quota_enabled")
        if allowed_value is not None and allowed_value not in {"0", "1"}:
            raise ValueError("invalid persisted Telegram access flag")
        if quota_value is not None and quota_value not in {"0", "1"}:
            raise ValueError("invalid persisted generation quota flag")
        username_observed = "telegram_username" in values
        username_value = values.get("telegram_username")
        return TelegramAccessState(
            access_allowed=(allowed_value == "1" if allowed_value is not None else None),
            generation_quota_enabled=(quota_value == "1" if quota_value is not None else None),
            username=(username_value or None) if username_observed else None,
            username_observed=username_observed,
        )

    async def is_telegram_access_allowed(self) -> bool:
        """Return the persisted access decision; missing state fails closed."""
        async with self._op_lock:
            row = await self._fetchone(
                "SELECT value FROM settings WHERE key = 'telegram_access_allowed'"
            )
        if row is None:
            return False
        value = str(row[0])
        if value not in {"0", "1"}:
            raise ValueError("invalid persisted Telegram access flag")
        return value == "1"

    async def is_generation_quota_enabled(self) -> bool:
        """Return the persisted class; missing state fails closed as restricted."""
        async with self._op_lock:
            row = await self._fetchone(
                "SELECT value FROM settings WHERE key = 'generation_quota_enabled'"
            )
        if row is None:
            return True
        value = str(row[0])
        if value not in {"0", "1"}:
            raise ValueError("invalid persisted generation quota flag")
        return value == "1"

    async def can_forward_generation_outbox(self, event: OutboxEvent) -> bool:
        """Authorize one generation-creating outbox event from durable state.

        Trusted users may forward their normal generation intent. Restricted
        users may forward only quota-admitted stable demand or validated repair
        for a learner-owned item. Denied or unclassified users fail closed.
        """
        if event.event_kind not in {"anchor_hwm", "form_demand"}:
            raise ValueError("generation outbox authorization requires generation intent")
        async with self._op_lock:
            rows = await self._fetchall(
                "SELECT key, value FROM settings "
                "WHERE key IN ('telegram_access_allowed', 'generation_quota_enabled')"
            )
            values = {str(row["key"]): str(row["value"]) for row in rows}
            allowed_value = values.get("telegram_access_allowed")
            quota_value = values.get("generation_quota_enabled")
            if allowed_value is not None and allowed_value not in {"0", "1"}:
                raise ValueError("invalid persisted Telegram access flag")
            if quota_value is not None and quota_value not in {"0", "1"}:
                raise ValueError("invalid persisted generation quota flag")
            if allowed_value != "1":
                return False
            if quota_value == "0":
                return True

            payload = event.payload
            generation = payload.get("demand_generation")
            if event.event_kind == "form_demand" and generation == "repair":
                self._validate_unrestricted_repair_event(event)
                return await self._repair_event_is_owned_unlocked(event)

            admission_identity = self._generation_admission_event_identity(event.event_key)
            if admission_identity is None:
                return False
            base_event_key, session_id = admission_identity

            if event.event_kind == "anchor_hwm":
                pair_id = payload.get("pair_id")
                learning_rank = payload.get("rank")
                if (
                    type(pair_id) is not int
                    or type(learning_rank) is not int
                    or pair_id < 1
                    or learning_rank < 1
                    or payload != {"pair_id": pair_id, "rank": learning_rank}
                    or base_event_key != f"anchor-demand:{pair_id}:{learning_rank}"
                ):
                    return False
                row = await self._fetchone(
                    "SELECT 1 FROM generation_trigger_events "
                    "WHERE trigger_key = ? AND session_id = ? "
                    "AND demand_kind = 'anchor_rank' AND pair_id = ? AND learning_rank = ? "
                    "LIMIT 1",
                    (
                        f"generation-trigger:{session_id}:{base_event_key}",
                        session_id,
                        pair_id,
                        learning_rank,
                    ),
                )
                return row is not None

            pair_id = payload.get("pair_id")
            learning_item_id = payload.get("learning_item_id")
            if (
                event.event_kind != "form_demand"
                or generation != "scheduler"
                or type(pair_id) is not int
                or type(learning_item_id) is not int
                or pair_id < 1
                or learning_item_id < 1
                or payload
                != {
                    "pair_id": pair_id,
                    "learning_item_id": learning_item_id,
                    "demand_generation": "scheduler",
                }
                or base_event_key != f"form-demand:{pair_id}:{learning_item_id}:scheduler"
            ):
                return False
            row = await self._fetchone(
                "SELECT 1 FROM generation_trigger_events "
                "WHERE trigger_key = ? AND session_id = ? "
                "AND demand_kind = 'form_item' AND pair_id = ? AND learning_item_id = ? "
                "LIMIT 1",
                (
                    f"generation-trigger:{session_id}:{base_event_key}",
                    session_id,
                    pair_id,
                    learning_item_id,
                ),
            )
            return row is not None

    async def list_admitted_generation_form_keys(self) -> set[tuple[int, int]]:
        """Return form demands that passed restricted-user admission at least once."""
        async with self._op_lock:
            rows = await self._fetchall(
                "SELECT pair_id, learning_item_id FROM generation_trigger_events "
                "WHERE demand_kind = 'form_item'"
            )
        return {
            (int(row["pair_id"]), int(row["learning_item_id"]))
            for row in rows
            if row["learning_item_id"] is not None
        }

    async def list_admitted_generation_pair_ids(self) -> set[int]:
        """Return pairs for which restricted supply was admitted at least once."""
        async with self._op_lock:
            rows = await self._fetchall("SELECT DISTINCT pair_id FROM generation_trigger_events")
        return {int(row["pair_id"]) for row in rows}

    async def set_mode_and_topics(self, mode: Mode, topic_ids: list[str]) -> None:
        """Persist a compatible mode/topic selection as one logical update."""
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                await self._db.executemany(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (
                        ("mode", mode.value),
                        ("topics", self._canonical_json(topic_ids)),
                    ),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def get_tts_speed(self) -> TTSSpeed:
        async with self._op_lock:
            row = await self._fetchone("SELECT value FROM settings WHERE key = 'tts_speed'")
        try:
            return TTSSpeed(str(row[0]).strip().lower()) if row is not None else TTSSpeed.NORMAL
        except ValueError:
            LOGGER.warning("Invalid persisted TTS speed; falling back to normal")
            return TTSSpeed.NORMAL

    async def set_tts_speed(self, speed: TTSSpeed) -> None:
        async with self._op_lock:
            try:
                await self._db.execute(
                    "INSERT INTO settings (key, value) VALUES ('tts_speed', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (speed.value,),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def get_grammar_note_level(self) -> GrammarNoteLevel:
        async with self._op_lock:
            row = await self._fetchone(
                "SELECT value FROM settings WHERE key = 'grammar_note_level'"
            )
        try:
            return (
                GrammarNoteLevel(str(row[0]).strip().lower())
                if row is not None
                else GrammarNoteLevel.STANDARD
            )
        except ValueError:
            LOGGER.warning("Invalid persisted grammar-note level; falling back to standard")
            return GrammarNoteLevel.STANDARD

    async def set_grammar_note_level(self, level: GrammarNoteLevel) -> None:
        async with self._op_lock:
            try:
                await self._db.execute(
                    "INSERT INTO settings (key, value) VALUES ('grammar_note_level', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (level.value,),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    # Sessions

    async def start_session(self, topic_id: str, mode: Mode, *, at: datetime | None = None) -> int:
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                unfinished = await self._fetchone(
                    "SELECT decision_id FROM active_session_state "
                    "WHERE id = 1 AND decision_state != 'completed'"
                )
                if unfinished is not None:
                    raise RuntimeError(
                        "an unfinished scheduler decision must be restored before a new session"
                    )
                # A crash after a successful outcome can leave only the
                # session envelope open. Its counters are already durable, so
                # close that stale envelope before creating the next one.
                await self._db.execute(
                    "UPDATE sessions SET finished_at = ? WHERE finished_at IS NULL",
                    (now,),
                )
                cursor = await self._db.execute(
                    "INSERT INTO sessions (topic_id, mode, started_at) VALUES (?, ?, ?)",
                    (self._clean(topic_id, "topic_id"), mode.value, now),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        if cursor.lastrowid is None:
            raise RuntimeError("session insert returned no id")
        return int(cursor.lastrowid)

    async def finish_session(
        self,
        session_id: int,
        units_completed: int,
        units_correct: int,
        *,
        at: datetime | None = None,
    ) -> None:
        if units_completed < 0 or units_correct < 0 or units_correct > units_completed:
            raise ValueError("session unit counts are invalid")
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                cursor = await self._db.execute(
                    "UPDATE sessions SET finished_at = ?, "
                    "units_completed = MAX(units_completed, ?), "
                    "units_correct = MAX(units_correct, ?) "
                    "WHERE id = ?",
                    (now, units_completed, units_correct, session_id),
                )
                if cursor.rowcount != 1:
                    raise ValueError("unknown session")
                await self._db.execute(
                    "UPDATE active_session_state "
                    "SET decision_state = 'completed', "
                    "completed_at = COALESCE(completed_at, ?), updated_at = ? "
                    "WHERE id = 1 "
                    "AND CAST(json_extract(payload_json, '$.session_id') AS INTEGER) = ?",
                    (now, now, session_id),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def session_is_open(self, session_id: int) -> bool:
        async with self._op_lock:
            row = await self._fetchone(
                "SELECT 1 FROM sessions WHERE id = ? AND finished_at IS NULL",
                (session_id,),
            )
        return row is not None

    # Scheduler state and decisions

    async def ensure_pair_state(
        self,
        *,
        pair_id: int,
        topic_id: str,
        mode: Mode,
        policy_version: str,
        at: datetime | None = None,
    ) -> UserPairState:
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                await self._ensure_pair_unlocked(
                    pair_id=pair_id,
                    topic_id=topic_id,
                    mode=mode,
                    policy_version=policy_version,
                    now=now,
                )
                row = await self._fetchone(
                    "SELECT * FROM user_pair_state WHERE pair_id = ?",
                    (pair_id,),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        if row is None:
            raise RuntimeError("pair-state UPSERT returned no row")
        return self._row_to_pair(row)

    async def load_scheduler_state(
        self,
        *,
        now: datetime,
        mode: Mode | None = None,
        pair_id: int | None = None,
    ) -> SchedulerUserState:
        """Read one immutable user-only snapshot; shared candidates are external."""
        instant = self._aware(now)
        clauses: list[str] = []
        params: list[object] = []
        if mode is not None:
            clauses.append("mode = ?")
            params.append(mode.value)
        if pair_id is not None:
            clauses.append("pair_id = ?")
            params.append(pair_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

        async with self._op_lock:
            await self._db.execute("BEGIN")
            try:
                clock = await self._fetchone("SELECT * FROM user_clock WHERE id = 1")
                pair_rows = await self._fetchall(
                    f"SELECT * FROM user_pair_state{where} ORDER BY pair_id",
                    params,
                )
                selected_pair_ids = [int(row["pair_id"]) for row in pair_rows]
                lemma_rows = await self._rows_for_ids(
                    table="user_lemma_state",
                    column="pair_id",
                    ids=selected_pair_ids,
                    order_by="pair_id, learning_rank, pair_lemma_id",
                )
                form_rows = await self._rows_for_ids(
                    table="user_form_state",
                    column="pair_id",
                    ids=selected_pair_ids,
                    order_by="next_review_at, learning_item_id",
                )
                active_row = await self._fetchone(
                    "SELECT * FROM active_session_state "
                    "WHERE id = 1 AND decision_state != 'completed'"
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        if clock is None:
            raise RuntimeError("user clock singleton is missing")
        forms = tuple(self._row_to_form(row) for row in form_rows)
        return SchedulerUserState(
            activity_seq=int(clock["activity_seq"]),
            next_decision_seq=int(clock["next_decision_seq"]),
            pairs=tuple(self._row_to_pair(row) for row in pair_rows),
            lemmas=tuple(self._row_to_lemma(row) for row in lemma_rows),
            forms=forms,
            due_forms=tuple(form for form in forms if form.due(instant)),
            active_decision=self._row_to_decision(active_row) if active_row else None,
        )

    async def load_completed_session_recovery(self) -> CompletedSessionRecovery | None:
        """Load a committed outcome left in an otherwise still-open session."""
        async with self._op_lock:
            row = await self._fetchone(
                """
                SELECT active_session_state.*,
                       sessions.units_completed AS session_units_completed,
                       sessions.units_correct AS session_units_correct
                FROM active_session_state
                JOIN sessions
                  ON sessions.id = CAST(
                      json_extract(active_session_state.payload_json, '$.session_id')
                      AS INTEGER
                  )
                WHERE active_session_state.id = 1
                  AND active_session_state.decision_state = 'completed'
                  AND active_session_state.success_application_id IS NOT NULL
                  AND sessions.finished_at IS NULL
                """
            )
        if row is None:
            return None
        units_completed = int(row["session_units_completed"])
        units_correct = int(row["session_units_correct"])
        if units_completed < 1 or not 0 <= units_correct <= units_completed:
            raise ValueError("completed session recovery counters are invalid")
        return CompletedSessionRecovery(
            decision=self._row_to_decision(row),
            units_completed=units_completed,
            units_correct=units_correct,
        )

    async def reserve_decision(
        self,
        reservation: DecisionReservation,
        *,
        outbox_events: Sequence[OutboxEvent] = (),
        at: datetime | None = None,
    ) -> ActiveDecision:
        self._validate_reservation(reservation)
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                existing = await self._fetchone("SELECT * FROM active_session_state WHERE id = 1")
                if (
                    existing is not None
                    and str(existing["reservation_key"]) == reservation.reservation_key
                ):
                    self._assert_same_reservation(existing, reservation)
                    await self._db.commit()
                    return self._row_to_decision(existing)
                if existing is not None and str(existing["decision_state"]) != "completed":
                    raise RuntimeError("an unfinished scheduler decision is already active")
                if existing is not None:
                    await self._db.execute("DELETE FROM active_session_state WHERE id = 1")

                await self._ensure_pair_unlocked(
                    pair_id=reservation.pair_id,
                    topic_id=reservation.topic_id,
                    mode=reservation.mode,
                    policy_version=reservation.policy_version,
                    now=now,
                )
                clock = await self._fetchone(
                    "SELECT next_decision_seq FROM user_clock WHERE id = 1"
                )
                if clock is None:
                    raise RuntimeError("user clock singleton is missing")
                decision_id = int(clock["next_decision_seq"])
                await self._db.execute(
                    "UPDATE user_clock SET next_decision_seq = ?, updated_at = ? WHERE id = 1",
                    (decision_id + 1, now),
                )
                await self._db.execute(
                    """
                    INSERT INTO active_session_state (
                        id, decision_id, reservation_key, decision_kind, reason_code,
                        policy_version, decision_state, pair_id, pair_lemma_id, learning_item_id,
                        card_version_id, lexeme_id, lexeme_form_id, topic_id, mode,
                        learning_rank, lemma, slot_id, stage, is_anchor, is_novel,
                        catalog_content_signature, projection_signature,
                        ranking_policy_version, payload_json, presentation_confirmed,
                        reserved_at, updated_at
                    ) VALUES (
                        1, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, 0, ?, ?
                    )
                    """,
                    (
                        decision_id,
                        reservation.reservation_key,
                        reservation.decision_kind,
                        reservation.reason_code,
                        reservation.policy_version,
                        reservation.pair_id,
                        reservation.pair_lemma_id,
                        reservation.learning_item_id,
                        reservation.card_version_id,
                        reservation.lexeme_id,
                        reservation.lexeme_form_id,
                        reservation.topic_id,
                        reservation.mode.value,
                        reservation.learning_rank,
                        reservation.lemma,
                        reservation.slot_id,
                        reservation.stage,
                        int(reservation.is_anchor),
                        int(reservation.is_novel),
                        reservation.catalog_content_signature,
                        reservation.projection_signature,
                        reservation.ranking_policy_version,
                        self._canonical_json(reservation.payload),
                        now,
                        now,
                    ),
                )
                await self._append_outbox_unlocked(outbox_events, now=now)
                row = await self._fetchone("SELECT * FROM active_session_state WHERE id = 1")
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        if row is None:
            raise RuntimeError("decision reservation returned no row")
        return self._row_to_decision(row)

    async def replace_unusable_active_card(
        self,
        decision_id: int,
        *,
        replacement_card_version_id: int,
        replacement_content_version: int,
        at: datetime | None = None,
    ) -> ActiveDecision:
        """Create a new monotonic presentation cycle for repaired content."""
        if min(decision_id, replacement_card_version_id, replacement_content_version) < 1:
            raise ValueError("repair decision and content-version IDs must be positive")
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                current = await self._require_decision_unlocked(decision_id)
                if str(current["decision_state"]) == "completed":
                    raise RuntimeError(
                        "a completed decision cannot be rebound to repaired content"
                    )
                if int(current["card_version_id"]) == replacement_card_version_id:
                    raise ValueError("replacement card version must differ from the unusable one")
                try:
                    payload = json.loads(str(current["payload_json"]))
                except (TypeError, ValueError) as exc:
                    raise ValueError("active decision payload is not valid JSON") from exc
                if not isinstance(payload, dict):
                    raise ValueError("active decision payload must be a JSON object")

                clock = await self._fetchone(
                    "SELECT next_decision_seq FROM user_clock WHERE id = 1"
                )
                if clock is None:
                    raise RuntimeError("user clock singleton is missing")
                replacement_decision_id = int(clock["next_decision_seq"])
                was_presented = bool(current["presentation_confirmed"])
                decision_kind = "review" if was_presented else str(current["decision_kind"])
                reason_code = (
                    "repaired_content_replay"
                    if was_presented
                    else "repaired_content_before_presentation"
                )
                payload["phase"] = "input"
                payload["lane"] = "review" if was_presented else decision_kind
                payload["content_version"] = replacement_content_version
                reservation_key = (
                    f"decision:{replacement_decision_id}:pair:{int(current['pair_id'])}:"
                    f"item:{int(current['learning_item_id'])}:"
                    f"version:{replacement_card_version_id}"
                )
                await self._db.execute(
                    "UPDATE user_clock SET next_decision_seq = ?, updated_at = ? WHERE id = 1",
                    (replacement_decision_id + 1, now),
                )
                cursor = await self._db.execute(
                    """
                    UPDATE active_session_state
                    SET decision_id = ?, reservation_key = ?, decision_kind = ?,
                        reason_code = ?, decision_state = 'reserved', card_version_id = ?,
                        is_novel = ?, payload_json = ?, presentation_confirmed = 0,
                        failure_application_id = NULL, success_application_id = NULL,
                        reserved_at = ?, presented_at = NULL, completed_at = NULL,
                        updated_at = ?
                    WHERE id = 1 AND decision_id = ?
                    """,
                    (
                        replacement_decision_id,
                        reservation_key,
                        decision_kind,
                        reason_code,
                        replacement_card_version_id,
                        int(bool(current["is_novel"]) and not was_presented),
                        self._canonical_json(payload),
                        now,
                        now,
                        decision_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("active repair decision replacement lost its owner")
                row = await self._fetchone("SELECT * FROM active_session_state WHERE id = 1")
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        if row is None:
            raise RuntimeError("repair decision replacement returned no row")
        return self._row_to_decision(row)

    async def confirm_presentation(
        self,
        decision_id: int,
        *,
        outbox_events: Sequence[OutboxEvent] = (),
        at: datetime | None = None,
    ) -> bool:
        """Confirm full delivery once and create SRS identity only now."""
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                decision = await self._require_decision_unlocked(decision_id)
                if bool(decision["presentation_confirmed"]):
                    await self._db.commit()
                    return False
                clock = await self._fetchone("SELECT activity_seq FROM user_clock WHERE id = 1")
                pair = await self._fetchone(
                    "SELECT * FROM user_pair_state WHERE pair_id = ?",
                    (int(decision["pair_id"]),),
                )
                if clock is None or pair is None:
                    raise RuntimeError("decision references missing user clock or pair state")
                activity_seq = int(clock["activity_seq"])
                novel_seq = int(pair["novel_presentation_seq"])
                if bool(decision["is_novel"]):
                    novel_seq += 1

                await self._db.execute(
                    """
                    INSERT INTO user_lemma_state (
                        pair_lemma_id, pair_id, lexeme_id, learning_rank, lemma,
                        first_presented_at, first_presented_activity_seq,
                        highest_unlocked_stage, stage_unlocked_at,
                        stage_unlocked_activity_seq, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'core', ?, ?, ?, ?)
                    ON CONFLICT(pair_lemma_id) DO NOTHING
                    """,
                    (
                        int(decision["pair_lemma_id"]),
                        int(decision["pair_id"]),
                        int(decision["lexeme_id"]),
                        int(decision["learning_rank"]),
                        str(decision["lemma"]),
                        now,
                        activity_seq,
                        now,
                        activity_seq,
                        now,
                        now,
                    ),
                )
                await self._assert_lemma_identity_unlocked(decision)

                form = await self._fetchone(
                    "SELECT * FROM user_form_state WHERE learning_item_id = ?",
                    (int(decision["learning_item_id"]),),
                )
                if form is None:
                    await self._db.execute(
                        """
                        INSERT INTO user_form_state (
                            learning_item_id, pair_id, pair_lemma_id, lexeme_id,
                            lexeme_form_id, last_card_version_id, topic_id, mode,
                            learning_rank, lemma, slot_id, stage, is_anchor,
                            catalog_content_signature, projection_signature,
                            ranking_policy_version, first_presented_at,
                            last_presented_at, presentation_count,
                            last_presentation_decision_id, next_review_at,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                  ?, ?, 1, ?, ?, ?, ?)
                        """,
                        self._decision_form_insert_params(decision, now=now),
                    )
                else:
                    self._assert_form_identity(decision, form)
                    await self._db.execute(
                        """
                        UPDATE user_form_state
                        SET last_card_version_id = ?, last_presented_at = ?,
                            presentation_count = presentation_count + 1,
                            last_presentation_decision_id = ?,
                            failure_application_id = NULL,
                            success_application_id = NULL,
                            updated_at = ?
                        WHERE learning_item_id = ?
                        """,
                        (
                            int(decision["card_version_id"]),
                            now,
                            decision_id,
                            now,
                            int(decision["learning_item_id"]),
                        ),
                    )

                await self._db.execute(
                    """
                    UPDATE user_lemma_state
                    SET last_form_presented_at = ?,
                        last_form_presented_activity_seq = ?,
                        last_form_presented_novel_seq = ?,
                        pending_learning_item_id = CASE
                            WHEN pending_learning_item_id = ? THEN NULL
                            ELSE pending_learning_item_id END,
                        pending_eligible_at = CASE
                            WHEN pending_learning_item_id = ? THEN NULL
                            ELSE pending_eligible_at END,
                        pending_eligible_novel_seq = CASE
                            WHEN pending_learning_item_id = ? THEN NULL
                            ELSE pending_eligible_novel_seq END,
                        state_version = state_version + 1,
                        updated_at = ?
                    WHERE pair_lemma_id = ?
                    """,
                    (
                        now,
                        activity_seq,
                        novel_seq,
                        int(decision["learning_item_id"]),
                        int(decision["learning_item_id"]),
                        int(decision["learning_item_id"]),
                        now,
                        int(decision["pair_lemma_id"]),
                    ),
                )
                if bool(decision["is_novel"]):
                    await self._db.execute(
                        """
                        UPDATE user_pair_state
                        SET novel_presentation_seq = ?,
                            new_lane_phase = (new_lane_phase + 1) % 4,
                            known_form_debt = MIN(
                                ?,
                                MAX(
                                    0,
                                    known_form_debt + COALESCE(
                                        CAST(json_extract(payload_json, '$.debt_delta') AS INTEGER),
                                        CASE WHEN decision_kind = 'new_form' THEN -1 ELSE 0 END
                                    )
                                )
                            ),
                            last_novel_decision_id = ?,
                            last_novel_kind = CASE decision_kind
                                WHEN 'new_lemma' THEN 'new_lemma'
                                ELSE 'known_form' END,
                            updated_at = ?
                        FROM active_session_state
                        WHERE user_pair_state.pair_id = active_session_state.pair_id
                          AND active_session_state.id = 1
                        """,
                        (novel_seq, DEFAULT_MAX_FORM_DEBT, decision_id, now),
                    )
                await self._db.execute(
                    """
                    UPDATE active_session_state
                    SET decision_state = 'presented', presentation_confirmed = 1,
                        presented_at = ?, updated_at = ?
                    WHERE id = 1 AND decision_id = ?
                    """,
                    (now, now, decision_id),
                )
                await self._append_outbox_unlocked(outbox_events, now=now)
                await self._db.commit()
                return True
            except BaseException:
                await self._db.rollback()
                raise

    async def apply_incorrect(
        self,
        decision_id: int,
        *,
        application_id: str,
        quality: int,
        answer: str = "",
        at: datetime | None = None,
    ) -> OutcomeApplication:
        if quality not in (0, 1, 2):
            raise ValueError("incorrect quality must be 0, 1, or 2")
        app_id = self._clean(application_id, "application_id")
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                decision = await self._require_presented_decision_unlocked(decision_id)
                form = await self._require_form_for_decision_unlocked(decision)
                clock = await self._fetchone("SELECT activity_seq FROM user_clock WHERE id = 1")
                if clock is None:
                    raise RuntimeError("user clock singleton is missing")
                if str(decision["decision_state"]) == "completed":
                    await self._db.commit()
                    return OutcomeApplication(
                        applied=False,
                        completed=True,
                        activity_seq=int(clock["activity_seq"]),
                        form=self._row_to_form(form),
                    )
                if decision["failure_application_id"] is not None:
                    await self._db.commit()
                    return OutcomeApplication(
                        applied=False,
                        completed=False,
                        activity_seq=int(clock[0]),
                        form=self._row_to_form(form),
                    )
                lapses = int(form["lapses"]) + int(int(form["repetitions"]) > 0)
                await self._db.execute(
                    """
                    UPDATE user_form_state
                    SET failure_application_id = ?, last_answer = ?, last_quality = ?,
                        attempts = attempts + 1, failures = failures + 1,
                        lapses = ?, correct_streak = 0,
                        easiness = MAX(1.3, easiness - 0.2), repetitions = 0,
                        interval_days = 0, next_review_at = ?, updated_at = ?
                    WHERE learning_item_id = ?
                    """,
                    (
                        app_id,
                        answer,
                        quality,
                        lapses,
                        now,
                        now,
                        int(decision["learning_item_id"]),
                    ),
                )
                await self._db.execute(
                    """
                    UPDATE active_session_state
                    SET decision_state = 'answering', failure_application_id = ?,
                        updated_at = ? WHERE id = 1 AND decision_id = ?
                    """,
                    (app_id, now, decision_id),
                )
                form = await self._require_form_for_decision_unlocked(decision)
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        return OutcomeApplication(
            applied=True,
            completed=False,
            activity_seq=int(clock[0]),
            form=self._row_to_form(form),
        )

    async def apply_correct(
        self,
        decision_id: int,
        *,
        application_id: str,
        quality: int,
        answer: str = "",
        outbox_events: Sequence[OutboxEvent] = (),
        at: datetime | None = None,
    ) -> OutcomeApplication:
        if quality not in (3, 4, 5):
            raise ValueError("correct quality must be 3, 4, or 5")
        app_id = self._clean(application_id, "application_id")
        instant = self._aware(at)
        now = instant.isoformat(timespec="seconds")
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                decision = await self._require_presented_decision_unlocked(decision_id)
                form = await self._require_form_for_decision_unlocked(decision)
                clock = await self._fetchone("SELECT activity_seq FROM user_clock WHERE id = 1")
                if clock is None:
                    raise RuntimeError("user clock singleton is missing")
                if str(decision["decision_state"]) == "completed":
                    await self._db.commit()
                    return OutcomeApplication(
                        applied=False,
                        completed=True,
                        activity_seq=int(clock["activity_seq"]),
                        form=self._row_to_form(form),
                    )
                if decision["success_application_id"] is not None:
                    await self._db.commit()
                    return OutcomeApplication(
                        applied=False,
                        completed=True,
                        activity_seq=int(clock["activity_seq"]),
                        form=self._row_to_form(form),
                    )

                easiness = max(
                    1.3,
                    float(form["easiness"]) + 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02),
                )
                repetitions = int(form["repetitions"])
                if repetitions == 0:
                    interval_days = 1
                elif repetitions == 1:
                    interval_days = 6
                else:
                    interval_days = round(int(form["interval_days"]) * easiness)
                repetitions += 1
                next_review = (instant + timedelta(days=interval_days)).isoformat(
                    timespec="seconds"
                )
                activity_seq = int(clock["activity_seq"]) + 1
                await self._db.execute(
                    """
                    UPDATE user_form_state
                    SET success_application_id = ?, last_answer = ?, last_quality = ?,
                        attempts = attempts + 1, correct_streak = correct_streak + 1,
                        easiness = ?, repetitions = ?, interval_days = ?,
                        next_review_at = ?, updated_at = ?
                    WHERE learning_item_id = ?
                    """,
                    (
                        app_id,
                        answer,
                        quality,
                        easiness,
                        repetitions,
                        interval_days,
                        next_review,
                        now,
                        int(decision["learning_item_id"]),
                    ),
                )
                await self._db.execute(
                    "UPDATE user_clock SET activity_seq = ?, updated_at = ? WHERE id = 1",
                    (activity_seq, now),
                )
                session_id = self._decision_session_id(decision)
                if session_id is not None:
                    cursor = await self._db.execute(
                        "UPDATE sessions "
                        "SET units_completed = units_completed + 1, "
                        "units_correct = units_correct + 1 "
                        "WHERE id = ? AND finished_at IS NULL",
                        (session_id,),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError(
                            "active decision references a closed or missing session"
                        )
                await self._db.execute(
                    """
                    UPDATE user_pair_state
                    SET next_new_lemma_rank = CASE
                            WHEN ? = 1 THEN MAX(next_new_lemma_rank, ? + 1)
                            ELSE next_new_lemma_rank END,
                        last_completed_activity_seq = ?, updated_at = ?
                    WHERE pair_id = ?
                    """,
                    (
                        int(decision["is_anchor"]),
                        int(decision["learning_rank"]),
                        activity_seq,
                        now,
                        int(decision["pair_id"]),
                    ),
                )
                await self._db.execute(
                    """
                    UPDATE active_session_state
                    SET decision_state = 'completed', success_application_id = ?,
                        completed_at = ?, updated_at = ?
                    WHERE id = 1 AND decision_id = ?
                    """,
                    (app_id, now, now, decision_id),
                )
                await self._append_outbox_unlocked(outbox_events, now=now)
                form = await self._require_form_for_decision_unlocked(decision)
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        return OutcomeApplication(
            applied=True,
            completed=True,
            activity_seq=activity_seq,
            form=self._row_to_form(form),
        )

    async def set_pending_form(
        self,
        *,
        pair_lemma_id: int,
        learning_item_id: int,
        eligible_at: datetime,
        eligible_novel_seq: int,
        expected_version: int,
        unlock_stage: str | None = None,
        outbox_events: Sequence[OutboxEvent] = (),
    ) -> UserLemmaState:
        if learning_item_id < 1 or eligible_novel_seq < 0:
            raise ValueError("pending form identity and eligibility sequence are invalid")
        now = self._iso(None)
        eligible = self._iso(eligible_at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                row = await self._fetchone(
                    "SELECT * FROM user_lemma_state WHERE pair_lemma_id = ?",
                    (pair_lemma_id,),
                )
                if row is None:
                    raise ValueError("unknown pair lemma")
                if int(row["state_version"]) != expected_version:
                    raise RuntimeError("lemma state version conflict")
                pending = row["pending_learning_item_id"]
                if pending is not None and int(pending) != learning_item_id:
                    raise RuntimeError("one different pending form is already retained")
                stage = str(row["highest_unlocked_stage"])
                if unlock_stage is not None:
                    try:
                        current_index = LEARNING_STAGE_ORDER.index(stage)
                        requested_index = LEARNING_STAGE_ORDER.index(unlock_stage)  # type: ignore[arg-type]
                    except ValueError as exc:
                        raise ValueError("unknown learning stage") from exc
                    if requested_index < current_index:
                        raise ValueError("a stage cannot be relocked")
                    if pending is not None and requested_index != current_index:
                        raise RuntimeError("a retained pending form cannot change its stage")
                    # The pure disclosure policy proves that only one non-empty
                    # stage is opened. Raw index adjacency is intentionally not
                    # required because intervening catalog stages may be empty.
                    stage = unlock_stage
                await self._db.execute(
                    """
                    UPDATE user_lemma_state
                    SET pending_learning_item_id = ?, pending_eligible_at = ?,
                        pending_eligible_novel_seq = ?, highest_unlocked_stage = ?,
                        stage_unlocked_at = CASE
                            WHEN highest_unlocked_stage != ? THEN ? ELSE stage_unlocked_at END,
                        stage_unlocked_activity_seq = CASE
                            WHEN highest_unlocked_stage != ?
                            THEN (SELECT activity_seq FROM user_clock WHERE id = 1)
                            ELSE stage_unlocked_activity_seq END,
                        state_version = state_version + 1, updated_at = ?
                    WHERE pair_lemma_id = ? AND state_version = ?
                    """,
                    (
                        learning_item_id,
                        eligible,
                        eligible_novel_seq,
                        stage,
                        stage,
                        now,
                        stage,
                        now,
                        pair_lemma_id,
                        expected_version,
                    ),
                )
                await self._append_outbox_unlocked(outbox_events, now=now)
                updated = await self._fetchone(
                    "SELECT * FROM user_lemma_state WHERE pair_lemma_id = ?",
                    (pair_lemma_id,),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        if updated is None:
            raise RuntimeError("pending form update returned no row")
        return self._row_to_lemma(updated)

    # Review, stats, and outbox

    async def enqueue_outbox_events(
        self,
        events: Sequence[OutboxEvent],
        *,
        at: datetime | None = None,
    ) -> None:
        """Durably coalesce scheduler supply intent without advancing learner clocks."""
        if not events:
            return
        now = self._iso(at)
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                await self._append_outbox_unlocked(events, now=now)
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def admit_generation_triggers(
        self,
        trigger_events: Sequence[tuple[GenerationTrigger, OutboxEvent]],
        *,
        repair_events: Sequence[OutboxEvent] = (),
        repair_session_id: int | None = None,
        limit: int,
        window: timedelta,
        at: datetime | None = None,
    ) -> GenerationTriggerAdmission:
        """Atomically rate-limit novel generation and persist admitted demand."""
        if type(limit) is not int or limit < 1:
            raise ValueError("generation trigger limit must be positive")
        if window <= timedelta(0):
            raise ValueError("generation trigger window must be positive")

        unique: dict[str, tuple[GenerationTrigger, OutboxEvent]] = {}
        for trigger, event in trigger_events:
            self._validate_generation_trigger(trigger, event)
            existing = unique.get(trigger.trigger_key)
            if existing is not None and existing != (trigger, event):
                raise ValueError("generation trigger key was reused in one admission request")
            unique[trigger.trigger_key] = (trigger, event)
        controlled_event_keys = {event.event_key for _, event in unique.values()}
        if len(controlled_event_keys) != len(unique):
            raise ValueError("one outbox event cannot represent multiple generation triggers")
        for event in repair_events:
            self._validate_unrestricted_repair_event(event)
        if repair_events:
            if type(repair_session_id) is not int or repair_session_id < 1:
                raise ValueError("generation repair events require an open session ID")
        elif repair_session_id is not None:
            raise ValueError("generation repair session requires repair events")
        if controlled_event_keys & {event.event_key for event in repair_events}:
            raise ValueError("generation and repair outbox events must be disjoint")

        instant = self._aware(at)
        now = self._iso(instant)
        cutoff = self._iso(instant - window)
        admitted: list[str] = []
        blocked: list[str] = []
        retry_at: datetime | None = None

        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                if repair_session_id is not None:
                    await self._assert_open_session_unlocked(repair_session_id)
                for event in repair_events:
                    await self._assert_repair_event_context_unlocked(event)
                await self._append_outbox_unlocked(repair_events, now=now)
                count_row = await self._fetchone(
                    "SELECT COUNT(*) AS count "
                    "FROM generation_trigger_events "
                    "WHERE triggered_at > ? AND triggered_at <= ?",
                    (cutoff, now),
                )
                active_count = int(count_row["count"] or 0) if count_row else 0

                for trigger, event in unique.values():
                    row = await self._fetchone(
                        "SELECT * FROM generation_trigger_events WHERE trigger_key = ?",
                        (trigger.trigger_key,),
                    )
                    if row is not None:
                        self._assert_same_generation_trigger(row, trigger)
                        await self._append_outbox_unlocked(
                            (self._admitted_generation_event(trigger, event),),
                            now=now,
                        )
                        admitted.append(trigger.trigger_key)
                        continue
                    await self._assert_generation_trigger_context_unlocked(trigger)
                    if active_count >= limit:
                        blocked.append(trigger.trigger_key)
                        continue
                    await self._db.execute(
                        """
                        INSERT INTO generation_trigger_events (
                            trigger_key, session_id, pair_id, topic_id, mode,
                            demand_kind, learning_rank, learning_item_id, triggered_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            trigger.trigger_key,
                            trigger.session_id,
                            trigger.pair_id,
                            trigger.topic_id,
                            trigger.mode.value,
                            trigger.demand_kind,
                            trigger.learning_rank,
                            trigger.learning_item_id,
                            now,
                        ),
                    )
                    await self._append_outbox_unlocked(
                        (self._admitted_generation_event(trigger, event),),
                        now=now,
                    )
                    admitted.append(trigger.trigger_key)
                    active_count += 1

                if blocked:
                    # If the configured limit was lowered, expiry of the oldest
                    # row may still leave the learner at or above the new limit.
                    # Select the event whose expiry makes the active count < N.
                    release_row = await self._fetchone(
                        "SELECT triggered_at FROM generation_trigger_events "
                        "WHERE triggered_at > ? AND triggered_at <= ? "
                        "ORDER BY triggered_at, id "
                        "LIMIT 1 OFFSET ?",
                        (cutoff, now, active_count - limit),
                    )
                    if release_row is None:
                        raise RuntimeError("limited generation window has no release boundary")
                    retry_at = self._parse(release_row["triggered_at"]) + window
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

        return GenerationTriggerAdmission(
            admitted_trigger_keys=tuple(admitted),
            blocked_trigger_keys=tuple(blocked),
            events_in_window=active_count,
            retry_at=retry_at,
        )

    async def clear_active_decision(self) -> None:
        """Drop only the decision singleton; learner lemma/form progress is retained."""
        async with self._op_lock:
            try:
                await self._db.execute("DELETE FROM active_session_state WHERE id = 1")
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def retire_active_decision(self, *, at: datetime | None = None) -> None:
        """Unpin the current decision while retaining its novel-kind evidence."""
        now = self._iso(at)
        async with self._op_lock:
            try:
                await self._db.execute(
                    "UPDATE active_session_state "
                    "SET decision_state = 'completed', completed_at = COALESCE(completed_at, ?), "
                    "updated_at = ? WHERE id = 1",
                    (now, now),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    async def get_due_form_states(
        self,
        *,
        now: datetime,
        mode: Mode | None = None,
    ) -> tuple[UserFormState, ...]:
        clauses = ["suspended_at IS NULL", "next_review_at <= ?"]
        params: list[object] = [self._iso(now)]
        if mode is not None:
            clauses.append("mode = ?")
            params.append(mode.value)
        async with self._op_lock:
            rows = await self._fetchall(
                "SELECT * FROM user_form_state WHERE "
                + " AND ".join(clauses)
                + " ORDER BY next_review_at, first_presented_at, learning_item_id",
                params,
            )
        return tuple(self._row_to_form(row) for row in rows)

    async def get_review_form_states(
        self,
        *,
        now: datetime,
        mode: Mode | None = None,
        window: ReviewWindow = ReviewWindow.DAY,
    ) -> tuple[UserFormState, ...]:
        local_today = self._aware(now).astimezone().date()
        days = {ReviewWindow.DAY: 0, ReviewWindow.WEEK: 6, ReviewWindow.MONTH: 29}
        clauses: list[str] = ["suspended_at IS NULL"]
        params: list[object] = []
        if mode is not None:
            clauses.append("mode = ?")
            params.append(mode.value)
        if window != ReviewWindow.ALL:
            since = local_today - timedelta(days=days[window])
            clauses.append("date(first_presented_at, 'localtime') >= date(?)")
            params.append(since.isoformat())
            clauses.append("date(first_presented_at, 'localtime') <= date(?)")
            params.append(local_today.isoformat())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        async with self._op_lock:
            rows = await self._fetchall(
                "SELECT * FROM user_form_state"
                + where
                + " ORDER BY (next_review_at > ?) ASC, next_review_at, repetitions, "
                "easiness, learning_item_id",
                [*params, self._iso(now)],
            )
        return tuple(self._row_to_form(row) for row in rows)

    async def get_learning_stats(self, *, now: datetime) -> UserLearningStats:
        async with self._op_lock:
            await self._db.execute("BEGIN")
            try:
                row = await self._fetchone(
                    """
                    SELECT COUNT(DISTINCT pair_lemma_id) AS lemmas,
                           COUNT(*) AS forms,
                           SUM(last_quality >= 3 AND repetitions >= 1) AS acquired,
                           SUM(last_quality >= 3 AND repetitions >= 2
                               AND interval_days >= 6) AS stable,
                           SUM(last_quality >= 3 AND repetitions >= 3
                               AND interval_days >= 14) AS consolidated,
                           SUM(suspended_at IS NULL AND next_review_at <= ?) AS due
                    FROM user_form_state
                    """,
                    (self._iso(now),),
                )
                session = await self._fetchone(
                    "SELECT COUNT(*) AS sessions, COALESCE(SUM(units_completed), 0) AS units, "
                    "COALESCE(SUM(units_correct), 0) AS correct FROM sessions"
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        assert row is not None and session is not None
        return UserLearningStats(
            lemmas_introduced=int(row["lemmas"] or 0),
            forms_introduced=int(row["forms"] or 0),
            forms_acquired=int(row["acquired"] or 0),
            forms_stable=int(row["stable"] or 0),
            forms_consolidated=int(row["consolidated"] or 0),
            forms_due=int(row["due"] or 0),
            sessions=int(session["sessions"] or 0),
            units_completed=int(session["units"] or 0),
            units_correct=int(session["correct"] or 0),
        )

    async def list_pending_outbox(self, *, now: datetime, limit: int = 100) -> list[aiosqlite.Row]:
        if limit < 1:
            raise ValueError("outbox page limit must be positive")
        async with self._op_lock:
            return await self._fetchall(
                "SELECT * FROM scheduler_outbox WHERE status IN ('pending', 'failed') "
                "AND next_attempt_at <= ? ORDER BY id LIMIT ?",
                (self._iso(now), limit),
            )

    async def mark_outbox_delivered(self, event_key: str, *, at: datetime | None = None) -> bool:
        now = self._iso(at)
        async with self._op_lock:
            try:
                cursor = await self._db.execute(
                    "UPDATE scheduler_outbox SET status = 'delivered', attempts = attempts + 1, "
                    "delivered_at = ?, updated_at = ?, last_error = NULL WHERE event_key = ? "
                    "AND status != 'delivered'",
                    (now, now, event_key),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        return cursor.rowcount == 1

    async def mark_outbox_failed(
        self,
        event_key: str,
        *,
        error: str,
        next_attempt_at: datetime,
        at: datetime | None = None,
    ) -> bool:
        now = self._iso(at)
        async with self._op_lock:
            try:
                cursor = await self._db.execute(
                    "UPDATE scheduler_outbox SET status = 'failed', attempts = attempts + 1, "
                    "last_error = ?, next_attempt_at = ?, updated_at = ? "
                    "WHERE event_key = ? AND status != 'delivered'",
                    (error[:500], self._iso(next_attempt_at), now, event_key),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise
        return cursor.rowcount == 1

    async def reset_learning_state(self) -> None:
        """Reset the open v6 DB; destructive file deletion remains DBManager-owned."""
        async with self._op_lock:
            await self._db.execute("BEGIN IMMEDIATE")
            try:
                for table in (
                    "active_session_state",
                    "user_form_state",
                    "user_lemma_state",
                    "user_pair_state",
                    "scheduler_outbox",
                    "generation_trigger_events",
                    "sessions",
                ):
                    await self._db.execute(f"DELETE FROM {table}")
                await self._db.execute(
                    "UPDATE user_clock SET activity_seq = 0, next_decision_seq = 1, "
                    "updated_at = ? WHERE id = 1",
                    (self._iso(None),),
                )
                await self._db.commit()
            except BaseException:
                await self._db.rollback()
                raise

    # Internal transaction helpers

    async def _ensure_pair_unlocked(
        self,
        *,
        pair_id: int,
        topic_id: str,
        mode: Mode,
        policy_version: str,
        now: str,
    ) -> None:
        if pair_id <= 0:
            raise ValueError("pair_id must be positive")
        clean_topic = self._clean(topic_id, "topic_id")
        clean_policy = self._clean(policy_version, "policy_version")
        await self._db.execute(
            """
            INSERT INTO user_pair_state (
                pair_id, topic_id, mode, policy_version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(pair_id) DO NOTHING
            """,
            (
                pair_id,
                clean_topic,
                mode.value,
                clean_policy,
                now,
                now,
            ),
        )
        row = await self._fetchone(
            "SELECT topic_id, mode, policy_version FROM user_pair_state WHERE pair_id = ?",
            (pair_id,),
        )
        if row is None or (str(row["topic_id"]), str(row["mode"])) != (
            clean_topic,
            mode.value,
        ):
            raise ValueError("pair identity snapshot mismatch")
        if str(row["policy_version"]) != clean_policy:
            await self._db.execute(
                "UPDATE user_pair_state SET policy_version = ?, updated_at = ? WHERE pair_id = ?",
                (clean_policy, now, pair_id),
            )

    async def _require_decision_unlocked(self, decision_id: int) -> aiosqlite.Row:
        row = await self._fetchone(
            "SELECT * FROM active_session_state WHERE id = 1 AND decision_id = ?",
            (decision_id,),
        )
        if row is None:
            raise ValueError("unknown or stale scheduler decision")
        return row

    async def _require_presented_decision_unlocked(self, decision_id: int) -> aiosqlite.Row:
        row = await self._require_decision_unlocked(decision_id)
        if not bool(row["presentation_confirmed"]):
            raise RuntimeError("scheduler decision presentation is not confirmed")
        return row

    async def _require_form_for_decision_unlocked(
        self,
        decision: aiosqlite.Row,
    ) -> aiosqlite.Row:
        row = await self._fetchone(
            "SELECT * FROM user_form_state WHERE learning_item_id = ?",
            (int(decision["learning_item_id"]),),
        )
        if row is None:
            raise RuntimeError("confirmed decision has no user form state")
        if int(row["last_presentation_decision_id"]) != int(decision["decision_id"]):
            raise RuntimeError("answer targets a stale presentation cycle")
        return row

    async def _assert_lemma_identity_unlocked(self, decision: aiosqlite.Row) -> None:
        row = await self._fetchone(
            "SELECT * FROM user_lemma_state WHERE pair_lemma_id = ?",
            (int(decision["pair_lemma_id"]),),
        )
        if row is None:
            raise RuntimeError("lemma state insert returned no row")
        actual = (
            int(row["pair_id"]),
            int(row["lexeme_id"]),
            int(row["learning_rank"]),
            str(row["lemma"]),
        )
        expected = (
            int(decision["pair_id"]),
            int(decision["lexeme_id"]),
            int(decision["learning_rank"]),
            str(decision["lemma"]),
        )
        if actual != expected:
            raise ValueError("pair lemma identity snapshot mismatch")

    @staticmethod
    def _assert_form_identity(decision: aiosqlite.Row, form: aiosqlite.Row) -> None:
        actual = (
            int(form["pair_id"]),
            int(form["pair_lemma_id"]),
            int(form["lexeme_id"]),
            int(form["lexeme_form_id"]),
            str(form["topic_id"]),
            str(form["mode"]),
            int(form["learning_rank"]),
            str(form["lemma"]),
            str(form["slot_id"]),
            str(form["stage"]),
            bool(form["is_anchor"]),
            str(form["catalog_content_signature"]),
            str(form["projection_signature"]),
            str(form["ranking_policy_version"]),
        )
        expected = (
            int(decision["pair_id"]),
            int(decision["pair_lemma_id"]),
            int(decision["lexeme_id"]),
            int(decision["lexeme_form_id"]),
            str(decision["topic_id"]),
            str(decision["mode"]),
            int(decision["learning_rank"]),
            str(decision["lemma"]),
            str(decision["slot_id"]),
            str(decision["stage"]),
            bool(decision["is_anchor"]),
            str(decision["catalog_content_signature"]),
            str(decision["projection_signature"]),
            str(decision["ranking_policy_version"]),
        )
        if actual != expected:
            raise ValueError("learning item identity snapshot mismatch")

    @staticmethod
    def _decision_form_insert_params(decision: aiosqlite.Row, *, now: str) -> tuple[object, ...]:
        return (
            int(decision["learning_item_id"]),
            int(decision["pair_id"]),
            int(decision["pair_lemma_id"]),
            int(decision["lexeme_id"]),
            int(decision["lexeme_form_id"]),
            int(decision["card_version_id"]),
            str(decision["topic_id"]),
            str(decision["mode"]),
            int(decision["learning_rank"]),
            str(decision["lemma"]),
            str(decision["slot_id"]),
            str(decision["stage"]),
            int(decision["is_anchor"]),
            str(decision["catalog_content_signature"]),
            str(decision["projection_signature"]),
            str(decision["ranking_policy_version"]),
            now,
            now,
            int(decision["decision_id"]),
            now,
            now,
            now,
        )

    async def _append_outbox_unlocked(
        self,
        events: Sequence[OutboxEvent],
        *,
        now: str,
    ) -> None:
        for event in events:
            event_key = self._clean(event.event_key, "event_key")
            if event.event_kind not in {
                "anchor_hwm",
                "form_demand",
                "demand_cancel",
                "pair_deactivate",
            }:
                raise ValueError("unknown outbox event kind")
            if not isinstance(event.payload, dict):
                raise ValueError("outbox payload must be a JSON object")
            payload_json = self._canonical_json(event.payload)
            cursor = await self._db.execute(
                """
                INSERT INTO scheduler_outbox (
                    event_key, event_kind, payload_json, status, attempts,
                    next_attempt_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)
                ON CONFLICT(event_key) DO UPDATE SET
                    status = 'pending',
                    next_attempt_at = excluded.next_attempt_at,
                    updated_at = excluded.updated_at,
                    last_error = NULL,
                    delivered_at = NULL
                WHERE scheduler_outbox.event_kind = excluded.event_kind
                  AND scheduler_outbox.payload_json = excluded.payload_json
                """,
                (
                    event_key,
                    event.event_kind,
                    payload_json,
                    now,
                    now,
                    now,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"outbox event key {event_key!r} was reused for a different event"
                )

    @classmethod
    def _validate_generation_trigger(
        cls,
        trigger: GenerationTrigger,
        event: OutboxEvent,
    ) -> None:
        if (
            type(trigger.session_id) is not int
            or type(trigger.pair_id) is not int
            or min(trigger.session_id, trigger.pair_id) < 1
        ):
            raise ValueError("generation trigger stable IDs must be positive")
        if cls._clean(trigger.trigger_key, "trigger_key") != trigger.trigger_key:
            raise ValueError("generation trigger key must not contain surrounding whitespace")
        if cls._clean(trigger.topic_id, "topic_id") != trigger.topic_id:
            raise ValueError("generation trigger topic must not contain surrounding whitespace")
        if not isinstance(trigger.mode, Mode):
            raise ValueError("generation trigger mode is invalid")
        expected_trigger_key = f"generation-trigger:{trigger.session_id}:{event.event_key}"
        if trigger.trigger_key != expected_trigger_key:
            raise ValueError("generation trigger key does not match its session and demand")
        if trigger.demand_kind == "anchor_rank":
            if type(trigger.learning_rank) is not int or trigger.learning_rank < 1:
                raise ValueError("anchor generation trigger requires a positive rank")
            if trigger.learning_item_id is not None or event.event_kind != "anchor_hwm":
                raise ValueError("anchor generation trigger shape is invalid")
            expected = {"pair_id": trigger.pair_id, "rank": trigger.learning_rank}
            expected_event_key = f"anchor-demand:{trigger.pair_id}:{trigger.learning_rank}"
        elif trigger.demand_kind == "form_item":
            if type(trigger.learning_item_id) is not int or trigger.learning_item_id < 1:
                raise ValueError("form generation trigger requires a positive item ID")
            if trigger.learning_rank is not None or event.event_kind != "form_demand":
                raise ValueError("form generation trigger shape is invalid")
            expected = {
                "pair_id": trigger.pair_id,
                "learning_item_id": trigger.learning_item_id,
                "demand_generation": "scheduler",
            }
            expected_event_key = (
                f"form-demand:{trigger.pair_id}:{trigger.learning_item_id}:scheduler"
            )
        else:
            raise ValueError("unknown generation trigger kind")
        if event.payload != expected or event.event_key != expected_event_key:
            raise ValueError("generation trigger outbox payload is inconsistent")

    @staticmethod
    def _admitted_generation_event(
        trigger: GenerationTrigger,
        event: OutboxEvent,
    ) -> OutboxEvent:
        """Scope quota-controlled delivery evidence to its admitting session."""
        return OutboxEvent(
            event_key=(
                f"{event.event_key}{GENERATION_ADMISSION_EVENT_MARKER}{trigger.session_id}"
            ),
            event_kind=event.event_kind,
            payload=event.payload,
        )

    @staticmethod
    def _generation_admission_event_identity(event_key: str) -> tuple[str, int] | None:
        base_event_key, marker, raw_session_id = event_key.rpartition(
            GENERATION_ADMISSION_EVENT_MARKER
        )
        if (
            not marker
            or not base_event_key
            or not raw_session_id.isdigit()
            or raw_session_id.startswith("0")
        ):
            return None
        session_id = int(raw_session_id)
        return (base_event_key, session_id) if session_id > 0 else None

    @staticmethod
    def _validate_telegram_access_flags(
        *,
        access_allowed: bool,
        generation_quota_enabled: bool,
    ) -> None:
        if type(access_allowed) is not bool or type(generation_quota_enabled) is not bool:
            raise ValueError("Telegram access and generation quota flags must be boolean")
        if not access_allowed and not generation_quota_enabled:
            raise ValueError("denied Telegram access must keep generation quota enabled")

    async def _assert_generation_trigger_context_unlocked(
        self,
        trigger: GenerationTrigger,
    ) -> None:
        """Bind audit evidence to its durable session and known pair identity."""
        session = await self._fetchone(
            "SELECT topic_id, mode, finished_at FROM sessions WHERE id = ?",
            (trigger.session_id,),
        )
        if session is None:
            raise ValueError("generation trigger references an unknown session")
        if session["finished_at"] is not None:
            raise ValueError("generation trigger references a finished session")
        if (str(session["topic_id"]), str(session["mode"])) != (
            trigger.topic_id,
            trigger.mode.value,
        ):
            raise ValueError("generation trigger does not match its session topic and mode")
        pair = await self._fetchone(
            "SELECT topic_id, mode FROM user_pair_state WHERE pair_id = ?",
            (trigger.pair_id,),
        )
        if pair is None:
            raise ValueError("generation trigger references an unknown learner pair")
        if (str(pair["topic_id"]), str(pair["mode"])) != (
            trigger.topic_id,
            trigger.mode.value,
        ):
            raise ValueError("generation trigger does not match its learner pair")

    async def _assert_open_session_unlocked(self, session_id: int) -> None:
        session = await self._fetchone(
            "SELECT finished_at FROM sessions WHERE id = ?",
            (session_id,),
        )
        if session is None:
            raise ValueError("generation repair references an unknown session")
        if session["finished_at"] is not None:
            raise ValueError("generation repair references a finished session")

    @staticmethod
    def _validate_unrestricted_repair_event(event: OutboxEvent) -> None:
        """Keep the quota escape hatch limited to canonical item repair."""
        payload = event.payload
        if not isinstance(payload, dict):
            raise ValueError("generation repair event payload must be an object")
        pair_id = payload.get("pair_id")
        learning_item_id = payload.get("learning_item_id")
        if (
            event.event_kind != "form_demand"
            or type(pair_id) is not int
            or type(learning_item_id) is not int
            or pair_id < 1
            or learning_item_id < 1
        ):
            raise ValueError("generation repair event must be a repair demand")
        expected_payload = {
            "pair_id": pair_id,
            "learning_item_id": learning_item_id,
            "demand_generation": "repair",
        }
        if event.payload != expected_payload or event.event_key != (
            f"form-demand:{pair_id}:{learning_item_id}:repair"
        ):
            raise ValueError("generation repair event must be a canonical repair demand")

    async def _assert_repair_event_context_unlocked(self, event: OutboxEvent) -> None:
        if not await self._repair_event_is_owned_unlocked(event):
            raise ValueError("repair demand does not reference a learner-owned item")

    async def _repair_event_is_owned_unlocked(self, event: OutboxEvent) -> bool:
        pair_id = int(event.payload["pair_id"])
        learning_item_id = int(event.payload["learning_item_id"])
        owned = await self._fetchone(
            "SELECT 1 FROM user_form_state "
            "WHERE pair_id = ? AND learning_item_id = ? "
            "UNION ALL "
            "SELECT 1 FROM active_session_state "
            "WHERE pair_id = ? AND learning_item_id = ? LIMIT 1",
            (pair_id, learning_item_id, pair_id, learning_item_id),
        )
        return owned is not None

    @staticmethod
    def _assert_same_generation_trigger(
        row: aiosqlite.Row,
        trigger: GenerationTrigger,
    ) -> None:
        actual = (
            int(row["session_id"]),
            int(row["pair_id"]),
            str(row["topic_id"]),
            str(row["mode"]),
            str(row["demand_kind"]),
            UserRepo._optional_int(row["learning_rank"]),
            UserRepo._optional_int(row["learning_item_id"]),
        )
        expected = (
            trigger.session_id,
            trigger.pair_id,
            trigger.topic_id,
            trigger.mode.value,
            trigger.demand_kind,
            trigger.learning_rank,
            trigger.learning_item_id,
        )
        if actual != expected:
            raise ValueError("generation trigger key was reused for different evidence")

    @staticmethod
    def _validate_reservation(value: DecisionReservation) -> None:
        if not isinstance(value.payload, dict):
            raise ValueError("decision payload must be a JSON object")
        if (
            min(
                value.pair_id,
                value.pair_lemma_id,
                value.learning_item_id,
                value.card_version_id,
                value.lexeme_id,
                value.lexeme_form_id,
                value.learning_rank,
            )
            < 1
        ):
            raise ValueError("decision stable IDs and rank must be positive")
        if value.decision_kind not in {"new_lemma", "new_form", "review"}:
            raise ValueError("unknown decision kind")
        if value.stage not in LEARNING_STAGE_ORDER:
            raise ValueError("unknown learning stage")
        if value.decision_kind == "new_lemma" and not (value.is_novel and value.is_anchor):
            raise ValueError("new-lemma decisions must be novel anchors")
        if value.decision_kind == "new_form" and not (value.is_novel and not value.is_anchor):
            raise ValueError("new-form decisions must be novel non-anchors")
        if value.decision_kind == "review" and value.is_novel:
            raise ValueError("review decisions cannot be novel")
        raw_debt_delta = value.payload.get("debt_delta", 0)
        if isinstance(raw_debt_delta, bool) or not isinstance(raw_debt_delta, int):
            raise ValueError("decision debt_delta must be an integer")
        allowed_debt_deltas = {
            "new_lemma": {0, 1},
            "new_form": {-1, 0},
            "review": {0},
        }
        if raw_debt_delta not in allowed_debt_deltas[value.decision_kind]:
            raise ValueError("decision debt_delta is inconsistent with decision kind")
        for field, raw in (
            ("reservation_key", value.reservation_key),
            ("reason_code", value.reason_code),
            ("topic_id", value.topic_id),
            ("lemma", value.lemma),
            ("slot_id", value.slot_id),
            ("catalog_content_signature", value.catalog_content_signature),
            ("projection_signature", value.projection_signature),
            ("ranking_policy_version", value.ranking_policy_version),
            ("policy_version", value.policy_version),
        ):
            if UserRepo._clean(raw, field) != raw:
                raise ValueError(f"{field} must not contain surrounding whitespace")

    @classmethod
    def _assert_same_reservation(
        cls,
        row: aiosqlite.Row,
        reservation: DecisionReservation,
    ) -> None:
        actual = (
            str(row["decision_kind"]),
            str(row["reason_code"]),
            int(row["pair_id"]),
            int(row["pair_lemma_id"]),
            int(row["learning_item_id"]),
            int(row["card_version_id"]),
            int(row["lexeme_id"]),
            int(row["lexeme_form_id"]),
            str(row["topic_id"]),
            str(row["mode"]),
            int(row["learning_rank"]),
            str(row["lemma"]),
            str(row["slot_id"]),
            str(row["stage"]),
            bool(row["is_anchor"]),
            bool(row["is_novel"]),
            str(row["catalog_content_signature"]),
            str(row["projection_signature"]),
            str(row["ranking_policy_version"]),
            str(row["policy_version"]),
            str(row["payload_json"]),
        )
        expected = (
            reservation.decision_kind,
            reservation.reason_code,
            reservation.pair_id,
            reservation.pair_lemma_id,
            reservation.learning_item_id,
            reservation.card_version_id,
            reservation.lexeme_id,
            reservation.lexeme_form_id,
            reservation.topic_id,
            reservation.mode.value,
            reservation.learning_rank,
            reservation.lemma,
            reservation.slot_id,
            reservation.stage,
            reservation.is_anchor,
            reservation.is_novel,
            reservation.catalog_content_signature,
            reservation.projection_signature,
            reservation.ranking_policy_version,
            reservation.policy_version,
            cls._canonical_json(reservation.payload),
        )
        if actual != expected:
            raise ValueError("reservation key was reused for a different decision")

    @staticmethod
    def _decision_session_id(decision: aiosqlite.Row) -> int | None:
        try:
            payload = json.loads(str(decision["payload_json"]))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("active decision payload is not valid JSON") from exc
        if not isinstance(payload, dict) or "session_id" not in payload:
            return None
        raw = payload["session_id"]
        if isinstance(raw, bool):
            raise RuntimeError("active decision session_id is invalid")
        try:
            session_id = int(raw)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("active decision session_id is invalid") from exc
        if session_id <= 0:
            raise RuntimeError("active decision session_id is invalid")
        return session_id

    @staticmethod
    def _row_to_pair(row: aiosqlite.Row) -> UserPairState:
        return UserPairState(
            pair_id=int(row["pair_id"]),
            topic_id=str(row["topic_id"]),
            mode=Mode(str(row["mode"])),
            next_new_lemma_rank=int(row["next_new_lemma_rank"]),
            novel_presentation_seq=int(row["novel_presentation_seq"]),
            new_lane_phase=int(row["new_lane_phase"]),
            known_form_debt=int(row["known_form_debt"]),
            last_novel_decision_id=(
                int(row["last_novel_decision_id"])
                if row["last_novel_decision_id"] is not None
                else None
            ),
            last_novel_kind=(
                str(row["last_novel_kind"])  # type: ignore[arg-type]
                if "last_novel_kind" in row.keys() and row["last_novel_kind"] is not None
                else None
            ),
            last_completed_activity_seq=int(row["last_completed_activity_seq"]),
            policy_version=str(row["policy_version"]),
        )

    @staticmethod
    def _row_to_lemma(row: aiosqlite.Row) -> UserLemmaState:
        return UserLemmaState(
            pair_lemma_id=int(row["pair_lemma_id"]),
            pair_id=int(row["pair_id"]),
            lexeme_id=int(row["lexeme_id"]),
            learning_rank=int(row["learning_rank"]),
            lemma=str(row["lemma"]),
            first_presented_at=UserRepo._parse_optional(row["first_presented_at"]),
            first_presented_activity_seq=UserRepo._optional_int(
                row["first_presented_activity_seq"]
            ),
            highest_unlocked_stage=str(row["highest_unlocked_stage"]),  # type: ignore[arg-type]
            stage_unlocked_at=UserRepo._parse_optional(row["stage_unlocked_at"]),
            stage_unlocked_activity_seq=UserRepo._optional_int(row["stage_unlocked_activity_seq"]),
            last_form_presented_at=UserRepo._parse_optional(row["last_form_presented_at"]),
            last_form_presented_activity_seq=UserRepo._optional_int(
                row["last_form_presented_activity_seq"]
            ),
            last_form_presented_novel_seq=UserRepo._optional_int(
                row["last_form_presented_novel_seq"]
            ),
            pending_learning_item_id=UserRepo._optional_int(row["pending_learning_item_id"]),
            pending_eligible_at=UserRepo._parse_optional(row["pending_eligible_at"]),
            pending_eligible_novel_seq=UserRepo._optional_int(row["pending_eligible_novel_seq"]),
            state_version=int(row["state_version"]),
        )

    @staticmethod
    def _row_to_form(row: aiosqlite.Row) -> UserFormState:
        return UserFormState(
            learning_item_id=int(row["learning_item_id"]),
            pair_id=int(row["pair_id"]),
            pair_lemma_id=int(row["pair_lemma_id"]),
            lexeme_id=int(row["lexeme_id"]),
            lexeme_form_id=int(row["lexeme_form_id"]),
            last_card_version_id=int(row["last_card_version_id"]),
            topic_id=str(row["topic_id"]),
            mode=Mode(str(row["mode"])),
            learning_rank=int(row["learning_rank"]),
            lemma=str(row["lemma"]),
            slot_id=str(row["slot_id"]),
            stage=str(row["stage"]),  # type: ignore[arg-type]
            is_anchor=bool(row["is_anchor"]),
            first_presented_at=UserRepo._parse(row["first_presented_at"]),
            last_presented_at=UserRepo._parse(row["last_presented_at"]),
            presentation_count=int(row["presentation_count"]),
            last_presentation_decision_id=int(row["last_presentation_decision_id"]),
            failure_application_id=(
                str(row["failure_application_id"])
                if row["failure_application_id"] is not None
                else None
            ),
            success_application_id=(
                str(row["success_application_id"])
                if row["success_application_id"] is not None
                else None
            ),
            last_answer=str(row["last_answer"]) if row["last_answer"] is not None else None,
            last_quality=UserRepo._optional_int(row["last_quality"]),
            attempts=int(row["attempts"]),
            failures=int(row["failures"]),
            lapses=int(row["lapses"]),
            correct_streak=int(row["correct_streak"]),
            easiness=float(row["easiness"]),
            repetitions=int(row["repetitions"]),
            interval_days=int(row["interval_days"]),
            next_review_at=UserRepo._parse(row["next_review_at"]),
            suspended_at=UserRepo._parse_optional(row["suspended_at"]),
        )

    @staticmethod
    def _row_to_decision(row: aiosqlite.Row) -> ActiveDecision:
        payload = json.loads(str(row["payload_json"]))
        reservation = DecisionReservation(
            reservation_key=str(row["reservation_key"]),
            decision_kind=str(row["decision_kind"]),  # type: ignore[arg-type]
            reason_code=str(row["reason_code"]),
            pair_id=int(row["pair_id"]),
            pair_lemma_id=int(row["pair_lemma_id"]),
            learning_item_id=int(row["learning_item_id"]),
            card_version_id=int(row["card_version_id"]),
            lexeme_id=int(row["lexeme_id"]),
            lexeme_form_id=int(row["lexeme_form_id"]),
            topic_id=str(row["topic_id"]),
            mode=Mode(str(row["mode"])),
            learning_rank=int(row["learning_rank"]),
            lemma=str(row["lemma"]),
            slot_id=str(row["slot_id"]),
            stage=str(row["stage"]),  # type: ignore[arg-type]
            is_anchor=bool(row["is_anchor"]),
            is_novel=bool(row["is_novel"]),
            catalog_content_signature=str(row["catalog_content_signature"]),
            projection_signature=str(row["projection_signature"]),
            ranking_policy_version=str(row["ranking_policy_version"]),
            payload=payload if isinstance(payload, dict) else {},
            policy_version=str(row["policy_version"]),
        )
        return ActiveDecision(
            decision_id=int(row["decision_id"]),
            reservation=reservation,
            decision_state=str(row["decision_state"]),  # type: ignore[arg-type]
            presentation_confirmed=bool(row["presentation_confirmed"]),
            failure_application_id=(
                str(row["failure_application_id"])
                if row["failure_application_id"] is not None
                else None
            ),
            success_application_id=(
                str(row["success_application_id"])
                if row["success_application_id"] is not None
                else None
            ),
            reserved_at=UserRepo._parse(row["reserved_at"]),
            presented_at=UserRepo._parse_optional(row["presented_at"]),
            completed_at=UserRepo._parse_optional(row["completed_at"]),
        )

    async def _rows_for_ids(
        self,
        *,
        table: str,
        column: str,
        ids: Sequence[int],
        order_by: str,
    ) -> list[aiosqlite.Row]:
        if not ids:
            return []
        placeholders = ", ".join("?" for _ in ids)
        return await self._fetchall(
            f"SELECT * FROM {table} WHERE {column} IN ({placeholders}) ORDER BY {order_by}",
            ids,
        )

    async def _fetchone(
        self,
        sql: str,
        params: Sequence[object] = (),
    ) -> aiosqlite.Row | None:
        async with self._db.execute(sql, tuple(params)) as cursor:
            return await cursor.fetchone()

    async def _fetchall(
        self,
        sql: str,
        params: Sequence[object] = (),
    ) -> list[aiosqlite.Row]:
        async with self._db.execute(sql, tuple(params)) as cursor:
            return await cursor.fetchall()

    @staticmethod
    def _canonical_json(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _clean(value: str, field: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(f"{field} must not be empty")
        return cleaned

    @staticmethod
    def _aware(value: datetime | None) -> datetime:
        instant = value or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("repository timestamps must be offset-aware")
        return instant.astimezone(timezone.utc)

    @classmethod
    def _iso(cls, value: datetime | None) -> str:
        return cls._aware(value).isoformat(timespec="seconds")

    @staticmethod
    def _parse(value: object) -> datetime:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    @classmethod
    def _parse_optional(cls, value: object) -> datetime | None:
        return cls._parse(value) if value is not None else None

    @staticmethod
    def _optional_int(value: object) -> int | None:
        return int(value) if value is not None else None
