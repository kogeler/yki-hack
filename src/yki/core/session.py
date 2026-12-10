"""Crash-safe orchestration over the pure learner scheduler and stable inventory."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from yki.core.form_disclosure import (
    DisclosureFormCandidate,
    FormLearningProgress,
    LemmaDisclosureSnapshot,
    refresh_lemma_disclosure,
)
from yki.core.learning_policy import SchedulerPolicy
from yki.core.learning_scheduler import (
    PairSchedulingState,
    SchedulerCandidate,
    SchedulerSnapshot,
    SchedulingDecision,
    SupplyDemand,
    choose_scheduling_decision,
)
from yki.core.learning_state import (
    ActiveDecision,
    DecisionReservation,
    GenerationTrigger,
    OutboxEvent,
    SchedulerUserState,
    UserFormState,
    UserPairState,
)
from yki.core.message_formatter import SessionMessageFormatter
from yki.core.models import (
    GrammarNoteLevel,
    InventoryCard,
    Mode,
    Phase,
    ReviewWindow,
    SchedulableInventoryCandidate,
)
from yki.core.prefetch.observability import emit_event, scheduler_decision_fields
from yki.core.themes import ThemeCatalog
from yki.core.unit_quality import normalize_answer
from yki.db.repo import UserRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.defaults import (
    DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
    DEFAULT_REASONING_EFFORT,
    UNTRUSTED_GENERATION_WINDOW_HOURS,
)
from yki.llm.client import LLM_TRANSPORT_ONLINE, LLMClient
from yki.llm.prompt_inputs import LEARNER_FEEDBACK_ANSWER_MAX_CHARS
from yki.llm.prompts import FEEDBACK_SYSTEM_PROMPT, build_feedback_user_prompt
from yki.llm.prompt_spec import LEARNER_FEEDBACK, get_prompt_spec
from yki.llm.schemas import FeedbackOutput, LearningUnitOutput
from yki.llm.trace_sink import bind_trace_context
from yki.llm.thread_scope import LLMThreadScope

REVIEW_LLM_FALLBACK_SIMILARITY = 0.6
LOGGER = logging.getLogger(__name__)


@dataclass
class SessionState:
    """Ephemeral chat state; durable learner state lives in ``UserRepo``."""

    session_id: int = 0
    topic_id: str = ""
    mode: Mode = Mode.YKI
    pair_id: int | None = None
    current_unit: LearningUnitOutput | None = None
    current_phase: Phase = Phase.INPUT
    current_decision: ActiveDecision | None = None
    current_card: InventoryCard | None = None
    current_unit_is_review: bool = False
    current_has_kpt: bool = False
    units_completed: int = 0
    units_correct: int = 0
    response_id: str | None = None
    due_backlog_at_session_start: int = 0
    review_pattern_position: int = 0
    is_review: bool = False
    review_window: ReviewWindow = ReviewWindow.DAY
    review_item_ids: tuple[int, ...] = ()
    review_completed_item_ids: set[int] = field(default_factory=set)
    review_cards: list[UserFormState] = field(default_factory=list)
    review_index: int = 0
    current_review_card: UserFormState | None = None
    waiting_demands: tuple[SupplyDemand, ...] = ()
    generation_limited_until: datetime | None = None
    generation_limit_checked_at: datetime | None = None
    generation_limited_trigger_keys: tuple[str, ...] = ()
    generation_limit_notified_trigger_keys: set[str] = field(default_factory=set)
    last_answer: str = ""


class SessionOrchestrator:
    """Select, reserve, present, and score stable learning items exactly once."""

    def __init__(
        self,
        repo: UserRepo,
        llm: LLMClient,
        catalog: ThemeCatalog,
        shared: SharedInventoryRepo,
        *,
        user_id: int,
        policy: SchedulerPolicy | None = None,
        now: Callable[[], datetime] | None = None,
        effort: str = DEFAULT_REASONING_EFFORT,
        feedback_max_tokens: int = DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
        untrusted_generation_limit_24h: int | None = None,
    ) -> None:
        if shared is None:
            raise ValueError("SharedInventoryRepo is required for SessionOrchestrator")
        if user_id <= 0:
            raise ValueError("SessionOrchestrator requires a positive user_id")
        if untrusted_generation_limit_24h is not None and (
            type(untrusted_generation_limit_24h) is not int or untrusted_generation_limit_24h < 1
        ):
            raise ValueError("untrusted generation limit must be positive")
        self._repo = repo
        self._llm = llm
        self._catalog = catalog
        self._shared = shared
        self._user_id = user_id
        self._policy = policy or SchedulerPolicy()
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._effort = effort
        self._feedback_max_tokens = feedback_max_tokens
        self._untrusted_generation_limit_24h = untrusted_generation_limit_24h
        self._formatter = SessionMessageFormatter()

    @property
    def generation_quota_enabled(self) -> bool:
        """Whether this instance enforces the restricted-user generation quota."""
        return self._untrusted_generation_limit_24h is not None

    async def start_session(self, topic_id: str, mode: Mode) -> SessionState:
        pair = await self._shared.get_learning_pair(topic_id=topic_id, mode=mode)
        if pair is None:
            topic = self._catalog.get_topic(topic_id)
            if topic is None:
                raise ValueError(f"unknown lesson topic '{topic_id}'")
            pair = await self._shared.ensure_learning_pair(
                topic_id=topic_id,
                mode=mode,
                cefr_level=topic.cefr,
            )
        session_id = await self._repo.start_session(topic_id, mode, at=self._instant())
        due = await self._repo.get_due_form_states(now=self._instant(), mode=mode)
        state = SessionState(
            session_id=session_id,
            topic_id=topic_id,
            mode=mode,
            pair_id=pair.id if pair is not None else None,
            due_backlog_at_session_start=len(due),
        )
        if pair is not None:
            await self._repo.ensure_pair_state(
                pair_id=pair.id,
                topic_id=pair.topic_id,
                mode=pair.mode,
                policy_version=self._policy.version,
                at=self._instant(),
            )
        return state

    async def start_review_session(
        self,
        mode: Mode,
        review_window: ReviewWindow = ReviewWindow.DAY,
    ) -> SessionState | None:
        forms = await self._repo.get_review_form_states(
            now=self._instant(),
            mode=mode,
            window=review_window,
        )
        if not forms:
            return None
        first = forms[0]
        session_id = await self._repo.start_session(first.topic_id, mode, at=self._instant())
        return SessionState(
            session_id=session_id,
            topic_id=first.topic_id,
            mode=mode,
            pair_id=first.pair_id,
            due_backlog_at_session_start=len(forms),
            is_review=True,
            review_window=review_window,
            review_item_ids=tuple(form.learning_item_id for form in forms),
            review_cards=list(forms),
        )

    async def restore_active_session(self) -> SessionState | None:
        try:
            snapshot = await self._repo.load_scheduler_state(now=self._instant())
            active = snapshot.active_decision
            completed = None
            if active is None:
                completed = await self._repo.load_completed_session_recovery()
                if completed is None:
                    return None
                active = completed.decision
            payload = active.reservation.payload
            session_pair_id = int(payload.get("session_pair_id", active.reservation.pair_id))
            if session_pair_id < 1:
                raise ValueError("session pair ID must be positive")
            session_topic_id = str(
                payload.get("session_topic_id", active.reservation.topic_id)
            ).strip()
            if not session_topic_id:
                raise ValueError("session topic ID must not be empty")
            state = SessionState(
                session_id=int(payload["session_id"]),
                topic_id=session_topic_id,
                mode=active.reservation.mode,
                pair_id=session_pair_id,
                units_completed=int(payload.get("units_completed", 0)),
                units_correct=int(payload.get("units_correct", 0)),
                due_backlog_at_session_start=int(payload.get("due_backlog", 0)),
                review_pattern_position=int(payload.get("review_position", 0)),
                is_review=bool(payload.get("review_only", False)),
                review_window=ReviewWindow(str(payload.get("review_window", "day"))),
                review_item_ids=tuple(int(value) for value in payload.get("review_item_ids", [])),
                review_completed_item_ids={
                    int(value) for value in payload.get("review_completed_item_ids", [])
                },
            )
        except (KeyError, TypeError, ValueError):
            LOGGER.exception("Invalid canonical active decision payload")
            await self._repo.clear_active_decision()
            return None
        if completed is not None:
            state.units_completed = completed.units_completed
            state.units_correct = completed.units_correct
            state.review_pattern_position = completed.units_completed
            if state.is_review:
                item_id = active.reservation.learning_item_id
                if item_id not in state.review_item_ids:
                    LOGGER.error("Completed review decision is outside its frozen review queue")
                    await self._repo.clear_active_decision()
                    return None
                state.review_completed_item_ids.add(item_id)
                state.review_index = len(state.review_completed_item_ids)
            await self._refresh_disclosures(
                pair_id=active.reservation.pair_id,
                now=self._instant(),
            )
            return state
        await self._restore_current(state, active)
        return state

    async def activate_next_scheduled_unit(
        self,
        state: SessionState,
    ) -> LearningUnitOutput | None:
        """Return one pinned or newly reserved unit, or a durable waiter result."""
        now = self._instant()
        state.generation_limited_until = None
        state.generation_limit_checked_at = None
        state.generation_limited_trigger_keys = ()
        user = await self._repo.load_scheduler_state(now=now, mode=state.mode)
        if user.active_decision is not None:
            return await self._restore_current(state, user.active_decision)

        pair = self._select_pair_state(state, user)
        if pair is None:
            raise RuntimeError("active session has no matching learner pair state")
        shared_candidates = await self._shared.hydrate_schedulable_candidates(
            self._candidate_pair_ids(state=state, user=user, pair=pair, now=now)
        )
        candidates = self._scheduler_candidates(
            state=state,
            user=user,
            pair=pair,
            shared_candidates=shared_candidates,
            now=now,
        )
        scheduler_snapshot = SchedulerSnapshot(
            now=now,
            pair=self._pair_scheduling_state(pair),
            candidates=candidates,
            due_backlog_at_session_start=state.due_backlog_at_session_start,
            review_pattern_position=state.review_pattern_position,
        )
        decision = choose_scheduling_decision(scheduler_snapshot, policy=self._policy)
        if state.is_review:
            decision = self._review_only_decision(state, candidates, decision, now=now)
        emit_event(
            LOGGER,
            "scheduler_decision",
            **scheduler_decision_fields(decision, scheduler_snapshot),
        )
        state.waiting_demands = tuple(dict.fromkeys(decision.missing_demands))
        demand_events = self._events_for_demands(decision.missing_demands)
        if decision.candidate is None:
            if self._untrusted_generation_limit_24h is None:
                await self._repo.enqueue_outbox_events(demand_events, at=now)
            else:
                await self._admit_untrusted_demands(
                    state=state,
                    user=user,
                    candidates=candidates,
                    demands=state.waiting_demands,
                    at=now,
                )
            return None

        inventory = self._inventory_for_candidate(shared_candidates, decision.candidate)
        if inventory is None:
            demand = self._repair_demand(decision.candidate)
            state.waiting_demands = tuple(dict.fromkeys((*state.waiting_demands, demand)))
            if self._untrusted_generation_limit_24h is None:
                await self._repo.enqueue_outbox_events(
                    self._events_for_demands(state.waiting_demands),
                    at=now,
                )
            else:
                await self._admit_untrusted_demands(
                    state=state,
                    user=user,
                    candidates=candidates,
                    demands=state.waiting_demands,
                    at=now,
                )
            return None

        if self._untrusted_generation_limit_24h is not None:
            await self._admit_untrusted_demands(
                state=state,
                user=user,
                candidates=candidates,
                demands=state.waiting_demands,
                at=now,
            )
            demand_events = ()

        reservation = self._reservation(
            state=state,
            user=user,
            inventory=inventory,
            decision=decision,
        )
        active = await self._repo.reserve_decision(
            reservation,
            outbox_events=demand_events,
            at=now,
        )
        self._set_current(state, active, inventory)
        # A ready fallback may be presented while repair for an earlier
        # preferred item remains outstanding. Preserve that evidence in the
        # ephemeral state as well as in the durable outbox.
        if self._untrusted_generation_limit_24h is None:
            state.waiting_demands = decision.missing_demands
        return state.current_unit

    async def has_ready_scheduled_unit(self, state: SessionState) -> bool:
        """Read-only waiter probe; never reserve, demand, or advance a clock."""
        now = self._instant()
        user = await self._repo.load_scheduler_state(now=now, mode=state.mode)
        active = user.active_decision
        if active is not None:
            cards = await self._shared.hydrate_card_versions([active.reservation.card_version_id])
            if active.reservation.card_version_id in cards:
                return True
            replacements = await self._shared.hydrate_items([active.reservation.learning_item_id])
            return active.reservation.learning_item_id in replacements
        pair = self._select_pair_state(state, user)
        if pair is None:
            return False
        shared_candidates = await self._shared.hydrate_schedulable_candidates(
            self._candidate_pair_ids(state=state, user=user, pair=pair, now=now)
        )
        candidates = self._scheduler_candidates(
            state=state,
            user=user,
            pair=pair,
            shared_candidates=shared_candidates,
            now=now,
        )
        decision = choose_scheduling_decision(
            SchedulerSnapshot(
                now=now,
                pair=self._pair_scheduling_state(pair),
                candidates=candidates,
                due_backlog_at_session_start=state.due_backlog_at_session_start,
                review_pattern_position=state.review_pattern_position,
            ),
            policy=self._policy,
        )
        if state.is_review:
            decision = self._review_only_decision(state, candidates, decision, now=now)
        return decision.candidate is not None and decision.candidate.ready

    async def confirm_current_presentation(self, state: SessionState) -> bool:
        """Confirm delivery only after Telegram sent the entire presentation."""
        active = state.current_decision
        if active is None:
            raise RuntimeError("No current scheduler decision to confirm")
        events: tuple[OutboxEvent, ...] = ()
        if active.reservation.decision_kind == "new_form":
            events = (self._form_demand_cancel_event(active.reservation),)
        applied = await self._repo.confirm_presentation(
            active.decision_id,
            outbox_events=events,
            at=self._instant(),
        )
        refreshed = await self._repo.load_scheduler_state(now=self._instant())
        if refreshed.active_decision is not None:
            state.current_decision = refreshed.active_decision
        state.current_phase = Phase.RETRIEVAL
        return applied

    async def evaluate_answer(
        self,
        state: SessionState,
        learner_answer: str,
    ) -> FeedbackOutput:
        if state.current_unit is None or state.current_decision is None:
            raise RuntimeError("No current unit to evaluate against")
        learner_answer = learner_answer.strip()
        state.last_answer = learner_answer
        expected = state.current_unit.correct_answer.strip()
        normalized_expected = normalize_answer(expected)
        normalized_learner = normalize_answer(learner_answer)
        if normalized_expected and normalized_learner == normalized_expected:
            state.current_phase = Phase.FEEDBACK
            return FeedbackOutput(is_correct=True, correction="", explanation_ru="")

        if state.current_unit_is_review and not self._should_use_llm_review_check(
            normalized_learner,
            normalized_expected,
        ):
            state.current_phase = Phase.FEEDBACK
            return self._incorrect_feedback(expected)

        if not learner_answer or len(learner_answer) > LEARNER_FEEDBACK_ANSWER_MAX_CHARS:
            state.current_phase = Phase.FEEDBACK
            return self._incorrect_feedback(expected)

        unit = state.current_unit
        prompt = build_feedback_user_prompt(
            mode=state.mode.value,
            exercise_type=unit.exercise_type,
            exercise_prompt=unit.exercise_prompt,
            correct_answer=expected,
            learner_answer=learner_answer,
            target_lemma=unit.target_lemma,
            target_form_fi=unit.target_form_fi,
            form_focus=unit.form_focus,
        )
        workflow = "review_feedback" if state.current_unit_is_review else "session_feedback"
        try:
            pair = await self._shared.get_learning_pair_by_id(
                state.current_decision.reservation.pair_id
            )
            if pair is None:
                raise RuntimeError("feedback decision references an unknown learning pair")
            with bind_trace_context(workflow=workflow):
                capabilities = self._llm.capabilities
                prompt_spec = get_prompt_spec(LEARNER_FEEDBACK)
                feedback, response_id = await self._llm.generate(
                    system_prompt=FEEDBACK_SYSTEM_PROMPT,
                    user_prompt=prompt,
                    schema=FeedbackOutput,
                    effort=self._effort,
                    max_tokens=self._feedback_max_tokens,
                    previous_response_id=(
                        state.response_id if capabilities.explicit_response_chaining else None
                    ),
                    prompt_cache_key=f"feedback:{prompt_spec.fingerprint}",
                    transport=LLM_TRANSPORT_ONLINE,
                    thread_scope=LLMThreadScope.learner_feedback(
                        user_id=self._user_id,
                        topic_id=pair.topic_id,
                        cefr_level=pair.cefr_level,
                        mode=pair.mode.value,
                    ),
                    prompt_spec=prompt_spec,
                )
        except Exception:
            LOGGER.exception("Feedback fallback failed")
            feedback = self._incorrect_feedback(expected)
            response_id = state.response_id
        state.response_id = (
            response_id if self._llm.capabilities.explicit_response_chaining else ""
        )
        state.current_phase = Phase.FEEDBACK
        return feedback

    async def complete_unit(self, state: SessionState, was_correct: bool) -> None:
        """Apply one failure or eventual success for the active presentation cycle."""
        active = state.current_decision
        if active is None:
            return
        now = self._instant()
        if not was_correct:
            await self._repo.apply_incorrect(
                active.decision_id,
                application_id=f"decision:{active.decision_id}:failure",
                quality=1,
                answer=state.last_answer,
                at=now,
            )
            refreshed = await self._repo.load_scheduler_state(now=now)
            state.current_decision = refreshed.active_decision
            state.current_phase = Phase.RETRIEVAL
            return

        events: tuple[OutboxEvent, ...] = ()
        reservation = active.reservation
        if reservation.is_anchor and self._untrusted_generation_limit_24h is None:
            next_rank = reservation.learning_rank + 1
            events = (
                OutboxEvent(
                    event_key=f"anchor-hwm:{reservation.pair_id}:{next_rank}",
                    event_kind="anchor_hwm",
                    payload={"pair_id": reservation.pair_id, "rank": next_rank},
                ),
            )
        outcome = await self._repo.apply_correct(
            active.decision_id,
            application_id=f"decision:{active.decision_id}:success",
            quality=4,
            answer=state.last_answer,
            outbox_events=events,
            at=now,
        )
        if outcome.applied:
            state.units_completed += 1
            state.units_correct += 1
            state.review_pattern_position += 1
            if state.is_review:
                state.review_completed_item_ids.add(reservation.learning_item_id)
                state.review_index = len(state.review_completed_item_ids)
            await self._refresh_disclosures(pair_id=reservation.pair_id, now=now)
        state.current_phase = Phase.SPACING
        state.current_unit = None
        state.current_decision = None
        state.current_card = None
        state.current_unit_is_review = False
        state.current_review_card = None
        state.waiting_demands = ()

    async def reconcile_active_state(self, state: SessionState) -> None:
        snapshot = await self._repo.load_scheduler_state(now=self._instant())
        if snapshot.active_decision is None:
            if state.current_decision is not None:
                state.current_decision = None
                state.current_card = None
                state.current_unit = None
            return
        await self._restore_current(state, snapshot.active_decision)

    async def finish_session(self, state: SessionState) -> dict[str, int]:
        await self._repo.finish_session(
            state.session_id,
            units_completed=state.units_completed,
            units_correct=state.units_correct,
            at=self._instant(),
        )
        return {
            "units_completed": state.units_completed,
            "units_correct": state.units_correct,
        }

    async def drop_active_session(self, state: SessionState | None = None) -> None:
        if state is not None and state.session_id:
            try:
                await self.finish_session(state)
            except Exception:
                LOGGER.exception("Failed to finish session before emergency drop")
        await self._repo.clear_active_decision()

    def has_more_review_cards(self, state: SessionState) -> bool:
        return bool(set(state.review_item_ids) - state.review_completed_item_ids)

    def format_input_phase(self, unit: LearningUnitOutput) -> str:
        return self._formatter.format_input_phase(unit)

    async def get_grammar_note_level(self) -> GrammarNoteLevel:
        return await self._repo.get_grammar_note_level()

    def format_noticing_phase(
        self,
        unit: LearningUnitOutput,
        level: GrammarNoteLevel,
    ) -> str | None:
        return self._formatter.format_noticing_phase(
            unit,
            level=level,
        )

    def format_retrieval_phase(self, unit: LearningUnitOutput) -> str:
        return self._formatter.format_retrieval_phase(unit)

    def format_feedback(self, feedback: FeedbackOutput) -> str:
        return self._formatter.format_feedback(feedback)

    def format_review_prompt(self, unit: LearningUnitOutput) -> str:
        return self._formatter.format_review_prompt(unit)

    def format_review_retry(self, feedback: FeedbackOutput) -> str:
        return self._formatter.format_review_retry(feedback)

    async def _restore_current(
        self,
        state: SessionState,
        active: ActiveDecision,
    ) -> LearningUnitOutput | None:
        reservation = active.reservation
        candidate = SchedulerCandidate(
            lane=(
                "new_lemma"
                if reservation.decision_kind == "new_lemma"
                else "known_form"
                if reservation.decision_kind == "new_form"
                else "review"
            ),
            pair_id=reservation.pair_id,
            pair_lemma_id=reservation.pair_lemma_id,
            learning_item_id=reservation.learning_item_id,
            learning_rank=reservation.learning_rank,
            ready=True,
            is_anchor=reservation.is_anchor,
            stage=reservation.stage,
        )
        pair_state = await self._repo.load_scheduler_state(
            now=self._instant(),
            pair_id=reservation.pair_id,
        )
        if not pair_state.pairs:
            return None
        pinned = None
        retry = None
        if active.failure_application_id is not None:
            retry = candidate
        else:
            pinned = SchedulingDecision(
                kind=(
                    "new_lemma"
                    if reservation.decision_kind == "new_lemma"
                    else "known_form"
                    if reservation.decision_kind == "new_form"
                    else "review"
                ),
                reason_code=reservation.reason_code,
                candidate=candidate,
                tie_break=(reservation.learning_item_id,),
            )
        restored = choose_scheduling_decision(
            SchedulerSnapshot(
                now=self._instant(),
                pair=self._pair_scheduling_state(pair_state.pairs[0]),
                candidates=(),
                due_backlog_at_session_start=state.due_backlog_at_session_start,
                review_pattern_position=state.review_pattern_position,
                pinned_decision=pinned,
                retry_candidate=retry,
            ),
            policy=self._policy,
        )
        if restored.kind not in {"restore", "retry"}:
            raise RuntimeError("unfinished decision did not retain scheduler precedence")
        cards = await self._shared.hydrate_card_versions([reservation.card_version_id])
        card = cards.get(reservation.card_version_id)
        state.current_decision = active
        if card is None:
            replacements = await self._shared.hydrate_items([reservation.learning_item_id])
            replacement = replacements.get(reservation.learning_item_id)
            if replacement is not None:
                self._assert_replacement_card_identity(reservation, replacement)
                if replacement.card_version_id != reservation.card_version_id:
                    active = await self._repo.replace_unusable_active_card(
                        active.decision_id,
                        replacement_card_version_id=replacement.card_version_id,
                        replacement_content_version=replacement.content_version,
                        at=self._instant(),
                    )
                self._set_current(state, active, replacement)
                return state.current_unit
            demand = self._repair_demand(candidate)
            state.waiting_demands = (demand,)
            state.current_card = None
            state.current_unit = None
            now = self._instant()
            if self._untrusted_generation_limit_24h is None:
                await self._repo.enqueue_outbox_events(
                    (
                        self._form_demand_event(
                            pair_id=reservation.pair_id,
                            learning_item_id=reservation.learning_item_id,
                            generation="repair",
                        ),
                    ),
                    at=now,
                )
            else:
                await self._admit_untrusted_demands(
                    state=state,
                    user=pair_state,
                    candidates=(candidate,),
                    demands=(demand,),
                    at=now,
                )
            return None
        self._set_current(state, active, card)
        state.current_phase = Phase.INPUT if not active.presentation_confirmed else Phase.RETRIEVAL
        return state.current_unit

    def _set_current(
        self,
        state: SessionState,
        active: ActiveDecision,
        card: InventoryCard,
    ) -> None:
        state.current_decision = active
        state.current_card = card
        state.current_unit = self._unit_from_card(card)
        state.current_phase = Phase.INPUT if not active.presentation_confirmed else Phase.RETRIEVAL
        state.current_unit_is_review = not active.reservation.is_novel
        state.current_has_kpt = card.has_consonant_gradation
        state.waiting_demands = ()
        if state.current_unit_is_review:
            state.current_review_card = next(
                (
                    item
                    for item in state.review_cards
                    if item.learning_item_id == card.learning_item_id
                ),
                None,
            )

    @staticmethod
    def _unit_from_card(card: InventoryCard) -> LearningUnitOutput:
        content = card.content
        return LearningUnitOutput(
            dialogue_fi=content.dialogue_fi,
            dialogue_ru=content.dialogue_ru,
            target_lemma=card.lemma,
            target_form_fi=card.target_form_fi,
            form_focus=card.slot_id,
            target_phrase_fi=content.phrase_fi,
            target_phrase_ru=content.phrase_ru,
            grammar_note_standard=content.grammar_note_standard,
            grammar_note_advanced=content.grammar_note_advanced,
            exercise_type=content.exercise_type,
            exercise_prompt=content.exercise_prompt,
            correct_answer=content.correct_answer,
            hints=list(content.hints),
        )

    def _scheduler_candidates(
        self,
        *,
        state: SessionState,
        user: SchedulerUserState,
        pair: UserPairState,
        shared_candidates: Sequence[SchedulableInventoryCandidate],
        now: datetime,
    ) -> tuple[SchedulerCandidate, ...]:
        forms = {form.learning_item_id: form for form in user.forms}
        lemmas = {lemma.pair_lemma_id: lemma for lemma in user.lemmas}
        candidates: list[SchedulerCandidate] = []
        for shared in shared_candidates:
            form = forms.get(shared.learning_item_id)
            lemma = lemmas.get(shared.pair_lemma_id)
            ready = (
                shared.availability_state == "ready"
                and shared.card_version_id is not None
                and shared.content is not None
            )
            lane: str | None = None
            next_review_at = None
            first_presented_at = None
            repetitions = 0
            easiness = 2.5
            if form is not None:
                if form.suspended_at is not None:
                    continue
                if state.is_review and form.learning_item_id not in state.review_item_ids:
                    continue
                if state.is_review and form.learning_item_id in state.review_completed_item_ids:
                    continue
                if form.unanswered:
                    lane = "unanswered"
                elif state.is_review or form.due(now):
                    lane = "review"
                else:
                    continue
                first_presented_at = form.first_presented_at
                next_review_at = form.next_review_at
                repetitions = form.repetitions
                easiness = form.easiness
            elif state.is_review:
                continue
            elif (
                shared.pair_id == pair.pair_id
                and shared.is_anchor
                and shared.learning_rank == pair.next_new_lemma_rank
            ):
                lane = "new_lemma"
            elif (
                shared.pair_id == pair.pair_id
                and lemma is not None
                and lemma.pending_learning_item_id == shared.learning_item_id
            ):
                lane = "known_form"
            if lane is None:
                continue
            candidates.append(
                SchedulerCandidate(
                    lane=lane,  # type: ignore[arg-type]
                    pair_id=shared.pair_id,
                    pair_lemma_id=shared.pair_lemma_id,
                    learning_item_id=shared.learning_item_id,
                    learning_rank=shared.learning_rank,
                    ready=ready,
                    is_anchor=shared.is_anchor,
                    first_presented_at=first_presented_at,
                    next_review_at=next_review_at,
                    repetitions=repetitions,
                    easiness=easiness,
                    eligible_at=lemma.pending_eligible_at if lemma is not None else None,
                    eligible_novel_seq=(
                        lemma.pending_eligible_novel_seq if lemma is not None else None
                    ),
                    last_lemma_extended_at=(
                        lemma.last_form_presented_at if lemma is not None else None
                    ),
                    stage=shared.stage,  # type: ignore[arg-type]
                    stage_rank=shared.stage_rank,
                )
            )
        return tuple(candidates)

    def _review_only_decision(
        self,
        state: SessionState,
        candidates: tuple[SchedulerCandidate, ...],
        decision: SchedulingDecision,
        *,
        now: datetime,
    ) -> SchedulingDecision:
        positions = {
            learning_item_id: index for index, learning_item_id in enumerate(state.review_item_ids)
        }
        ordered = tuple(
            sorted(
                (
                    candidate
                    for candidate in candidates
                    if candidate.lane in {"unanswered", "review"}
                ),
                key=lambda item: (
                    positions.get(item.learning_item_id, len(positions)),
                    item.learning_item_id,
                ),
            )
        )
        available = tuple(candidate for candidate in ordered if candidate.ready)
        if available:
            selected = available[0]
            selected_position = positions.get(selected.learning_item_id, len(positions))
            missing = tuple(
                self._repair_demand(candidate)
                for candidate in ordered
                if not candidate.ready
                and positions.get(candidate.learning_item_id, len(positions)) < selected_position
            )
            return SchedulingDecision(
                kind="review",
                reason_code=(
                    "explicit_review_window"
                    if not missing
                    else "explicit_review_unavailable_item_fallback"
                ),
                candidate=selected,
                tie_break=(selected_position, selected.learning_item_id),
                missing_demands=tuple(dict.fromkeys(missing)),
            )
        missing = tuple(
            self._repair_demand(candidate) for candidate in ordered if not candidate.ready
        )
        return SchedulingDecision(
            kind="no_ready_content",
            reason_code="explicit_review_exhausted_or_unavailable",
            candidate=None,
            tie_break=(len(state.review_completed_item_ids),),
            missing_demands=tuple(dict.fromkeys(missing)),
        )

    @staticmethod
    def _select_pair_state(
        state: SessionState,
        user: SchedulerUserState,
    ) -> UserPairState | None:
        if state.is_review:
            remaining = set(state.review_item_ids) - state.review_completed_item_ids
            form = next((item for item in user.forms if item.learning_item_id in remaining), None)
            if form is not None:
                return next((pair for pair in user.pairs if pair.pair_id == form.pair_id), None)
        return next((pair for pair in user.pairs if pair.pair_id == state.pair_id), None)

    @staticmethod
    def _candidate_pair_ids(
        *,
        state: SessionState,
        user: SchedulerUserState,
        pair: UserPairState,
        now: datetime,
    ) -> tuple[int, ...]:
        """Hydrate the active novel pair plus globally recoverable review identities."""
        pair_ids = {pair.pair_id}
        if state.is_review:
            remaining = set(state.review_item_ids) - state.review_completed_item_ids
            pair_ids.update(
                form.pair_id for form in user.forms if form.learning_item_id in remaining
            )
        else:
            pair_ids.update(
                form.pair_id for form in user.forms if form.unanswered or form.due(now)
            )
        return tuple(sorted(pair_ids))

    @staticmethod
    def _pair_scheduling_state(pair: UserPairState) -> PairSchedulingState:
        return PairSchedulingState(
            pair_id=pair.pair_id,
            next_new_lemma_rank=pair.next_new_lemma_rank,
            novel_presentation_seq=pair.novel_presentation_seq,
            new_lane_phase=pair.new_lane_phase,
            known_form_debt=pair.known_form_debt,
            last_novel_kind=pair.last_novel_kind,
        )

    @staticmethod
    def _inventory_for_candidate(
        shared_candidates: Sequence[SchedulableInventoryCandidate],
        candidate: SchedulerCandidate,
    ) -> InventoryCard | None:
        shared = next(
            (
                item
                for item in shared_candidates
                if item.learning_item_id == candidate.learning_item_id
            ),
            None,
        )
        if (
            shared is None
            or shared.card_version_id is None
            or shared.content_version is None
            or shared.content is None
            or shared.availability_state != "ready"
        ):
            return None
        return InventoryCard(
            learning_item_id=shared.learning_item_id,
            card_version_id=shared.card_version_id,
            content_version=shared.content_version,
            pair_id=shared.pair_id,
            pair_lemma_id=shared.pair_lemma_id,
            pair_form_item_id=0,
            lexeme_id=shared.lexeme_id,
            lexeme_form_id=shared.lexeme_form_id,
            topic_id=shared.topic_id,
            mode=shared.mode,
            learning_rank=shared.learning_rank,
            lemma=shared.lemma,
            slot_id=shared.slot_id,
            target_form_fi=shared.target_form_fi,
            stage=shared.stage,
            stage_rank=shared.stage_rank,
            is_anchor=shared.is_anchor,
            catalog_content_signature=shared.catalog_content_signature,
            projection_signature=shared.projection_signature,
            ranking_policy_version=shared.ranking_policy_version,
            has_consonant_gradation=shared.has_consonant_gradation,
            content=shared.content,
        )

    def _reservation(
        self,
        *,
        state: SessionState,
        user: SchedulerUserState,
        inventory: InventoryCard,
        decision: SchedulingDecision,
    ) -> DecisionReservation:
        kind = (
            "new_lemma"
            if decision.kind == "new_lemma"
            else "new_form"
            if decision.kind == "known_form"
            else "review"
        )
        return DecisionReservation(
            reservation_key=(
                f"decision:{user.next_decision_seq}:pair:{inventory.pair_id}:"
                f"item:{inventory.learning_item_id}:version:{inventory.card_version_id}"
            ),
            decision_kind=kind,
            reason_code=decision.reason_code,
            pair_id=inventory.pair_id,
            pair_lemma_id=inventory.pair_lemma_id,
            learning_item_id=inventory.learning_item_id,
            card_version_id=inventory.card_version_id,
            lexeme_id=inventory.lexeme_id,
            lexeme_form_id=inventory.lexeme_form_id,
            topic_id=inventory.topic_id,
            mode=inventory.mode,
            learning_rank=inventory.learning_rank,
            lemma=inventory.lemma,
            slot_id=inventory.slot_id,
            stage=inventory.stage,  # type: ignore[arg-type]
            is_anchor=inventory.is_anchor,
            is_novel=kind in {"new_lemma", "new_form"},
            catalog_content_signature=inventory.catalog_content_signature,
            projection_signature=inventory.projection_signature,
            ranking_policy_version=inventory.ranking_policy_version,
            payload={
                "phase": Phase.INPUT.value,
                "session_id": state.session_id,
                "session_topic_id": state.topic_id,
                "session_pair_id": state.pair_id,
                "units_completed": state.units_completed,
                "units_correct": state.units_correct,
                "due_backlog": state.due_backlog_at_session_start,
                "review_position": state.review_pattern_position,
                "review_only": state.is_review,
                "review_window": state.review_window.value,
                "review_item_ids": list(state.review_item_ids),
                "review_completed_item_ids": sorted(state.review_completed_item_ids),
                "lane": decision.kind,
                "debt_delta": decision.debt_delta,
                "content_version": inventory.content_version,
            },
            policy_version=self._policy.version,
        )

    @staticmethod
    def _assert_replacement_card_identity(
        reservation: DecisionReservation,
        replacement: InventoryCard,
    ) -> None:
        expected = (
            reservation.pair_id,
            reservation.pair_lemma_id,
            reservation.learning_item_id,
            reservation.lexeme_id,
            reservation.lexeme_form_id,
            reservation.topic_id,
            reservation.mode,
            reservation.learning_rank,
            reservation.lemma,
            reservation.slot_id,
            reservation.stage,
            reservation.is_anchor,
            reservation.catalog_content_signature,
            reservation.projection_signature,
            reservation.ranking_policy_version,
        )
        actual = (
            replacement.pair_id,
            replacement.pair_lemma_id,
            replacement.learning_item_id,
            replacement.lexeme_id,
            replacement.lexeme_form_id,
            replacement.topic_id,
            replacement.mode,
            replacement.learning_rank,
            replacement.lemma,
            replacement.slot_id,
            replacement.stage,
            replacement.is_anchor,
            replacement.catalog_content_signature,
            replacement.projection_signature,
            replacement.ranking_policy_version,
        )
        if actual != expected:
            raise ValueError("repaired card changed stable learning-item identity")

    async def _refresh_disclosures(self, *, pair_id: int, now: datetime) -> None:
        user = await self._repo.load_scheduler_state(now=now, pair_id=pair_id)
        if not user.pairs:
            return
        pair = user.pairs[0]
        shared = await self._shared.hydrate_schedulable_candidates([pair_id])
        forms = {form.learning_item_id: form for form in user.forms}
        by_lemma: dict[int, list[SchedulableInventoryCandidate]] = {}
        for item in shared:
            by_lemma.setdefault(item.pair_lemma_id, []).append(item)
        for lemma in user.lemmas:
            if lemma.first_presented_at is None or lemma.first_presented_activity_seq is None:
                continue
            candidates = tuple(
                DisclosureFormCandidate(
                    learning_item_id=item.learning_item_id,
                    lexeme_form_id=item.lexeme_form_id,
                    slot_id=item.slot_id,
                    stage=item.stage,  # type: ignore[arg-type]
                    stage_rank=item.stage_rank,
                    catalog_order=item.stage_rank,
                    progress=self._form_progress(forms.get(item.learning_item_id)),
                )
                for item in by_lemma.get(lemma.pair_lemma_id, [])
            )
            if not candidates:
                continue
            last_at = lemma.last_form_presented_at or lemma.first_presented_at
            last_activity = (
                lemma.last_form_presented_activity_seq
                if lemma.last_form_presented_activity_seq is not None
                else lemma.first_presented_activity_seq
            )
            refresh = refresh_lemma_disclosure(
                LemmaDisclosureSnapshot(
                    pair_lemma_id=lemma.pair_lemma_id,
                    learning_rank=lemma.learning_rank,
                    highest_unlocked_stage=lemma.highest_unlocked_stage,
                    first_presented_at=lemma.first_presented_at,
                    first_presented_activity_seq=lemma.first_presented_activity_seq,
                    last_form_presented_at=last_at,
                    last_form_presented_activity_seq=last_activity,
                    pair_novel_presentation_seq=pair.novel_presentation_seq,
                    pending_learning_item_id=lemma.pending_learning_item_id,
                    pending_eligible_at=lemma.pending_eligible_at,
                    pending_eligible_novel_seq=lemma.pending_eligible_novel_seq,
                    state_version=lemma.state_version,
                    forms=candidates,
                ),
                activity_seq=user.activity_seq,
                now=now,
                policy=self._policy,
            )
            if refresh.action != "create" or refresh.pending is None:
                continue
            event = self._form_demand_event(
                pair_id=pair_id,
                learning_item_id=refresh.pending.learning_item_id,
                generation="scheduler",
            )
            await self._repo.set_pending_form(
                pair_lemma_id=lemma.pair_lemma_id,
                learning_item_id=refresh.pending.learning_item_id,
                eligible_at=refresh.eligible_at or now,
                eligible_novel_seq=refresh.eligible_novel_seq or pair.novel_presentation_seq,
                expected_version=refresh.expected_state_version,
                unlock_stage=refresh.highest_unlocked_stage,
                outbox_events=((event,) if self._untrusted_generation_limit_24h is None else ()),
            )

    @staticmethod
    def _form_progress(form: UserFormState | None) -> FormLearningProgress | None:
        if form is None:
            return None
        return FormLearningProgress(
            first_presented_at=form.first_presented_at,
            last_presented_at=form.last_presented_at,
            last_quality=form.last_quality,
            repetitions=form.repetitions,
            interval_days=form.interval_days,
            lapses=form.lapses,
        )

    @staticmethod
    def _repair_demand(candidate: SchedulerCandidate) -> SupplyDemand:
        if candidate.is_anchor:
            return SupplyDemand(
                kind="anchor_rank",
                pair_id=candidate.pair_id,
                learning_rank=candidate.learning_rank,
            )
        return SupplyDemand(
            kind="form_item",
            pair_id=candidate.pair_id,
            learning_item_id=candidate.learning_item_id,
        )

    async def _admit_untrusted_demands(
        self,
        *,
        state: SessionState,
        user: SchedulerUserState,
        candidates: Sequence[SchedulerCandidate],
        demands: Sequence[SupplyDemand],
        at: datetime,
    ) -> None:
        """Persist repair demand and quota-controlled novel demand atomically."""
        limit = self._untrusted_generation_limit_24h
        if limit is None:
            raise RuntimeError("untrusted demand admission requires a configured limit")

        unique_demands = tuple(dict.fromkeys(demands))
        if not unique_demands:
            state.waiting_demands = ()
            return
        pair_by_id = {pair.pair_id: pair for pair in user.pairs}
        trigger_events: list[tuple[GenerationTrigger, OutboxEvent]] = []
        repair_events: list[OutboxEvent] = []
        trigger_key_by_demand: dict[SupplyDemand, str] = {}

        for demand in unique_demands:
            is_novel = self._is_novel_generation_demand(
                state=state,
                user=user,
                candidates=candidates,
                demand=demand,
            )
            if not is_novel:
                repair_events.append(
                    self._repair_event_for_demand(demand=demand, candidates=candidates)
                )
                continue

            events = self._events_for_demands((demand,))
            if len(events) != 1:
                raise RuntimeError("scheduler produced an invalid supply demand")
            event = events[0]

            pair = pair_by_id.get(demand.pair_id)
            if pair is None:
                raise RuntimeError("novel supply demand references an unknown learner pair")
            trigger_key = f"generation-trigger:{state.session_id}:{event.event_key}"
            trigger_key_by_demand[demand] = trigger_key
            trigger_events.append(
                (
                    GenerationTrigger(
                        trigger_key=trigger_key,
                        session_id=state.session_id,
                        pair_id=demand.pair_id,
                        topic_id=pair.topic_id,
                        mode=pair.mode,
                        demand_kind=demand.kind,
                        learning_rank=demand.learning_rank,
                        learning_item_id=demand.learning_item_id,
                    ),
                    event,
                )
            )

        admission = await self._repo.admit_generation_triggers(
            trigger_events,
            repair_events=repair_events,
            repair_session_id=state.session_id if repair_events else None,
            limit=limit,
            window=timedelta(hours=UNTRUSTED_GENERATION_WINDOW_HOURS),
            at=at,
        )
        admitted = set(admission.admitted_trigger_keys)
        state.waiting_demands = tuple(
            demand
            for demand in unique_demands
            if demand not in trigger_key_by_demand or trigger_key_by_demand[demand] in admitted
        )
        if admission.blocked_trigger_keys:
            state.generation_limited_until = admission.retry_at
            state.generation_limit_checked_at = at
            state.generation_limited_trigger_keys = admission.blocked_trigger_keys
            LOGGER.info(
                "Novel generation limited user_id=%s session_id=%s "
                "events_in_window=%d limit=%d blocked_count=%d retry_at=%s",
                self._user_id,
                state.session_id,
                admission.events_in_window,
                limit,
                len(admission.blocked_trigger_keys),
                admission.retry_at.isoformat() if admission.retry_at is not None else None,
            )

    @staticmethod
    def _is_novel_generation_demand(
        *,
        state: SessionState,
        user: SchedulerUserState,
        candidates: Sequence[SchedulerCandidate],
        demand: SupplyDemand,
    ) -> bool:
        """Distinguish a shared-buffer frontier miss from owned-card repair."""
        if state.is_review:
            return False
        active = user.active_decision
        if active is not None:
            reservation = active.reservation
            if (
                demand.kind == "anchor_rank"
                and reservation.is_anchor
                and reservation.pair_id == demand.pair_id
                and reservation.learning_rank == demand.learning_rank
            ) or (
                demand.kind == "form_item"
                and reservation.pair_id == demand.pair_id
                and reservation.learning_item_id == demand.learning_item_id
            ):
                # A pinned decision is already learner-owned even before its
                # presentation is confirmed and user_form_state exists.
                return False
        if demand.kind == "anchor_rank":
            matching = tuple(
                candidate
                for candidate in candidates
                if candidate.pair_id == demand.pair_id
                and candidate.is_anchor
                and candidate.learning_rank == demand.learning_rank
            )
            if any(candidate.lane in {"unanswered", "review"} for candidate in matching):
                return False
            if any(candidate.lane == "new_lemma" for candidate in matching):
                return True
            pair = next((item for item in user.pairs if item.pair_id == demand.pair_id), None)
            return (
                pair is not None
                and demand.learning_rank is not None
                and demand.learning_rank == pair.next_new_lemma_rank
            )
        if demand.kind == "form_item":
            matching = tuple(
                candidate
                for candidate in candidates
                if candidate.pair_id == demand.pair_id
                and candidate.learning_item_id == demand.learning_item_id
            )
            if any(candidate.lane in {"unanswered", "review"} for candidate in matching):
                return False
            return any(candidate.lane == "known_form" for candidate in matching)
        raise RuntimeError("scheduler produced an unknown supply demand kind")

    def _repair_event_for_demand(
        self,
        *,
        demand: SupplyDemand,
        candidates: Sequence[SchedulerCandidate],
    ) -> OutboxEvent:
        """Represent owned-item repair without activating proactive pair lanes."""
        learning_item_id = demand.learning_item_id
        if demand.kind == "anchor_rank":
            matching = next(
                (
                    candidate
                    for candidate in candidates
                    if candidate.pair_id == demand.pair_id
                    and candidate.is_anchor
                    and candidate.learning_rank == demand.learning_rank
                ),
                None,
            )
            if matching is None:
                raise RuntimeError("anchor repair demand has no stable learning item")
            learning_item_id = matching.learning_item_id
        if learning_item_id is None:
            raise RuntimeError("repair demand has no stable learning item")
        return self._form_demand_event(
            pair_id=demand.pair_id,
            learning_item_id=learning_item_id,
            generation="repair",
        )

    def _events_for_demands(
        self,
        demands: Sequence[SupplyDemand],
    ) -> tuple[OutboxEvent, ...]:
        events: list[OutboxEvent] = []
        for demand in dict.fromkeys(demands):
            if demand.kind == "anchor_rank" and demand.learning_rank is not None:
                events.append(
                    OutboxEvent(
                        event_key=f"anchor-demand:{demand.pair_id}:{demand.learning_rank}",
                        event_kind="anchor_hwm",
                        payload={"pair_id": demand.pair_id, "rank": demand.learning_rank},
                    )
                )
            elif demand.kind == "form_item" and demand.learning_item_id is not None:
                events.append(
                    self._form_demand_event(
                        pair_id=demand.pair_id,
                        learning_item_id=demand.learning_item_id,
                        generation="scheduler",
                    )
                )
        return tuple(events)

    @staticmethod
    def _form_demand_event(
        *,
        pair_id: int,
        learning_item_id: int,
        generation: str,
    ) -> OutboxEvent:
        return OutboxEvent(
            event_key=f"form-demand:{pair_id}:{learning_item_id}:{generation}",
            event_kind="form_demand",
            payload={
                "pair_id": pair_id,
                "learning_item_id": learning_item_id,
                "demand_generation": generation,
            },
        )

    @staticmethod
    def _form_demand_cancel_event(reservation: DecisionReservation) -> OutboxEvent:
        return OutboxEvent(
            event_key=(
                f"form-demand-cancel:{reservation.pair_id}:"
                f"{reservation.learning_item_id}:scheduler"
            ),
            event_kind="demand_cancel",
            payload={
                "pair_id": reservation.pair_id,
                "learning_item_id": reservation.learning_item_id,
                "demand_generation": "scheduler",
            },
        )

    @staticmethod
    def _incorrect_feedback(expected: str) -> FeedbackOutput:
        return FeedbackOutput(
            is_correct=False,
            correction=expected,
            explanation_ru="Есть ошибка в форме или написании фразы.",
        )

    @staticmethod
    def _should_use_llm_review_check(learner: str, expected: str) -> bool:
        if not learner:
            return False
        if SequenceMatcher(None, learner, expected).ratio() >= REVIEW_LLM_FALLBACK_SIMILARITY:
            return True
        return bool(set(learner.split()) & set(expected.split()))

    def _instant(self) -> datetime:
        value = self._now()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("session clock must return an offset-aware datetime")
        return value.astimezone(timezone.utc)
