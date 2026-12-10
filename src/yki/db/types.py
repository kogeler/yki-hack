"""Shared repository value types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, NamedTuple

from yki.core.models import Mode


class RankedLemma(NamedTuple):
    rank: int
    lemma: str
    frequency: int


@dataclass(frozen=True)
class FormPlanItem:
    step_index: int
    form_fi: str
    slot_id: str = ""
    lemma_type: str = ""
    catalog_level: str = ""
    catalog_signature: str = ""
    surface_shape: str = ""


@dataclass(frozen=True)
class FormPlanMeta:
    lemma_type: str = ""
    catalog_level: str = ""
    catalog_signature: str = ""
    omitted_slot_ids: tuple[str, ...] = field(default_factory=tuple)
    source: str = "llm"
    has_consonant_gradation: bool = False


class ActiveTopicMode(NamedTuple):
    topic_id: str
    mode: Mode
    user_count: int


@dataclass(frozen=True)
class LexemeRecord:
    id: int
    lemma_display: str
    lemma_normalized: str
    pos: str
    lexical_register: str
    lemma_type: str
    sense_key: str
    paradigm_key: str
    korp_pos: str
    is_proper_name: bool
    number_behavior: str
    number_behavior_evidence: str
    gradation_status: str
    gradation_evidence: dict[str, object]
    gradation_source: str
    has_consonant_gradation: bool


@dataclass(frozen=True)
class LexemeFormRecord:
    id: int
    lexeme_id: int
    slot_id: str
    surface_fi: str
    normalized_surface: str
    morph: dict[str, str]
    surface_shape: str
    variant_key: str
    language_register: str
    components: tuple[dict[str, str], ...]
    variant_evidence: dict[str, object]
    min_cefr: str
    catalog_content_signature: str


@dataclass(frozen=True)
class LexemeSlotAssessmentRecord:
    """Canonical terminal applicability for one lexeme/catalog slot."""

    lexeme_id: int
    slot_id: str
    applicability: str
    applicability_evidence: str
    catalog_content_signature: str


@dataclass(frozen=True)
class LearningPairRecord:
    id: int
    topic_id: str
    mode: Mode
    cefr_level: str


@dataclass(frozen=True)
class PairLemmaRecord:
    id: int
    pair_id: int
    learning_rank: int
    lexeme_id: int
    state: str
    anchor_lexeme_form_id: int | None
    catalog_content_signature: str
    projection_signature: str
    ranking_policy_version: str
    lemma_type_resolution_json: str


@dataclass(frozen=True)
class PairFormPublication:
    """One frozen form row supplied to atomic pair-lemma publication."""

    lexeme_form_id: int
    stage: str
    stage_rank: int
    priority_score: float
    evidence_status: str
    evidence_confidence: float
    is_anchor: bool
    projection_signature: str
    ranking_policy_version: str
    evidence_fingerprint: str


@dataclass(frozen=True)
class PreparedLearningItemRecord:
    """Stable logical item created before pair publication/content generation."""

    pair_form_item_id: int
    learning_item_id: int
    pair_lemma_id: int
    lexeme_form_id: int
    is_anchor: bool


@dataclass(frozen=True)
class PairSupplyState:
    pair_id: int
    requested_lemma_high_watermark: int
    ready_anchor_frontier: int
    active_user_count: int
    dispatcher_cursor: int
    policy_version: str


@dataclass(frozen=True)
class PairAnchorRankRecord:
    pair_lemma_id: int | None
    pair_id: int
    learning_rank: int
    lexeme_id: int | None
    state: str
    anchor_ready: bool
    reservation_attempts: int
    failure_count: int
    last_failure_code: str
    not_before: str | None


@dataclass(frozen=True)
class KorpSnapshotRecord:
    id: int
    lexeme_id: int
    corpus_id: str
    status: str
    lemma_total: int | None
    lemma_per_million: float | None
    evidence_fingerprint: str


DemandStatus = Literal["pending", "blocked", "satisfied", "withdrawn"]
REPAIR_DEMAND_SOURCE_PREFIX = "repair-src:"


@dataclass(frozen=True)
class FormSupplyDemandSpec:
    """One desired additional-form source found during reconciliation."""

    pair_id: int
    learning_item_id: int
    source_key: str
    urgency: int = 0
    availability_checked: bool = False
    ready_card_version_id: int | None = None


@dataclass(frozen=True)
class FormSupplyDemandRecord:
    id: int
    pair_id: int
    learning_item_id: int
    desired: bool
    status: DemandStatus
    urgency: int
    not_before: str | None
    blocked_reason: str
    satisfied_card_version_id: int | None
    state_version: int
    first_requested_at: str
    last_requested_at: str
    updated_at: str
    repair_requested: bool = False


@dataclass(frozen=True)
class FormSupplyDemandSourceRecord:
    id: int
    demand_id: int
    requester_key: str
    request_generation: str
    source_key: str
    urgency: int
    active: bool
    lease_expires_at: str
    last_reconciled_at: str
    absent_reconciliation_id: str | None
    withdrawal_eligible_at: str | None
    created_at: str
    updated_at: str
    withdrawn_at: str | None


@dataclass(frozen=True)
class SupplyDispatchStateRecord:
    cycle_sequence: int
    lane_cursor: int
    state_version: int
    updated_at: str


@dataclass(frozen=True)
class SupplyPairLaneStateRecord:
    pair_id: int
    lane: str
    service_count: int
    last_dispatch_sequence: int
    state_version: int
    updated_at: str


@dataclass(frozen=True)
class SupplyRunRecord:
    id: int
    run_kind: str
    pair_id: int
    lane: str
    work_key: str
    stage: str
    status: str
    context_json: str
    error_text: str
    lease_owner: str
    lease_expires_at: str | None
    created_at: str
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True)
class SupplyPrerequisiteWorkRecord:
    id: int
    owner_run_id: int | None
    resource_kind: str
    lexeme_id: int
    lexeme_form_id: int | None
    catalog_content_signature: str
    projection_signature: str
    policy_version: str
    state: str
    state_version: int
    checkpoint_json: str
    error_text: str
    lease_owner: str
    lease_expires_at: str | None
    created_at: str
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True)
class SupplyPrerequisiteWorkAcquireResult:
    row: SupplyPrerequisiteWorkRecord
    disposition: str

    @property
    def created(self) -> bool:
        return self.disposition == "created_new"


@dataclass(frozen=True)
class SupplyCardWorkRecord:
    id: int
    owner_run_id: int | None
    pair_id: int
    pair_lemma_id: int
    lexeme_id: int
    lexeme_form_id: int
    learning_item_id: int
    lane: str
    pair_rank: int
    content_policy_version: str
    projection_signature: str
    attempt_no: int
    custom_id: str
    request_fingerprint: str
    status: str
    state_version: int
    saved_card_version_id: int | None
    quality_issues_json: str
    error_text: str
    lease_owner: str
    lease_expires_at: str | None
    created_at: str
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True)
class SupplyCardWorkAcquireResult:
    row: SupplyCardWorkRecord | None
    disposition: str
    ready_card_version_id: int | None = None

    @property
    def created(self) -> bool:
        return self.disposition == "created_new"
