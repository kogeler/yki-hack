"""Domain enums and dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Mode(str, Enum):
    YKI = "yki"
    REAL_LIFE = "real_life"


class ReviewWindow(str, Enum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    ALL = "all"


class TTSSpeed(str, Enum):
    SLOW = "slow"
    NORMAL = "normal"
    FAST = "fast"


class GrammarNoteLevel(str, Enum):
    OFF = "off"
    STANDARD = "standard"
    ADVANCED = "advanced"


class Phase(str, Enum):
    INPUT = "input"
    NOTICING = "noticing"
    RETRIEVAL = "retrieval"
    FEEDBACK = "feedback"
    SPACING = "spacing"


@dataclass(frozen=True)
class InventoryCardContent:
    """Replaceable lesson content for one stable shared learning item."""

    phrase_fi: str
    phrase_ru: str
    dialogue_fi: str
    dialogue_ru: str
    exercise_type: str
    exercise_prompt: str
    correct_answer: str
    grammar_note_standard: str
    grammar_note_advanced: str
    hints: tuple[str, ...] = ()


@dataclass(frozen=True)
class InventoryCard:
    """Hydrated active inventory; IDs are identity, never learner progress."""

    learning_item_id: int
    card_version_id: int
    content_version: int
    pair_id: int
    pair_lemma_id: int
    pair_form_item_id: int
    lexeme_id: int
    lexeme_form_id: int
    topic_id: str
    mode: Mode
    learning_rank: int
    lemma: str
    slot_id: str
    target_form_fi: str
    stage: str
    stage_rank: int
    is_anchor: bool
    catalog_content_signature: str
    projection_signature: str
    ranking_policy_version: str
    has_consonant_gradation: bool
    content: InventoryCardContent


@dataclass(frozen=True)
class SchedulableInventoryCandidate:
    """Shared-only candidate hydrated independently from learner state."""

    pair_id: int
    pair_lemma_id: int
    learning_item_id: int
    lexeme_id: int
    lexeme_form_id: int
    card_version_id: int | None
    content_version: int | None
    topic_id: str
    mode: Mode
    learning_rank: int
    lemma: str
    slot_id: str
    target_form_fi: str
    stage: str
    stage_rank: int
    is_anchor: bool
    catalog_content_signature: str
    projection_signature: str
    ranking_policy_version: str
    has_consonant_gradation: bool
    availability_state: str
    content: InventoryCardContent | None


@dataclass
class SessionRecord:
    """A completed or in-progress learning session."""

    id: int | None = None
    topic_id: str = ""
    mode: Mode = Mode.YKI
    started_at: datetime | None = None
    finished_at: datetime | None = None
    units_completed: int = 0
    units_correct: int = 0
