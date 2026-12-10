"""Stable value objects for shared-supply work."""

from __future__ import annotations

from dataclasses import dataclass

from yki.core.morphology import ConsonantGradationStatus
from yki.llm.schemas import ConsonantGradationAssessment


@dataclass(frozen=True)
class SupplyTarget:
    """Signed prompt payload for one durable shared learning item."""

    pair_id: int
    pair_lemma_id: int
    lexeme_id: int
    lexeme_form_id: int
    learning_item_id: int
    lane: str
    pair_rank: int
    content_policy_version: str
    catalog_content_signature: str
    projection_signature: str
    ranking_policy_version: str
    lemma: str
    target_form_fi: str
    form_focus: str
    lemma_type: str
    part_of_speech: str
    lexical_register: str
    sense_gloss_ru: str
    has_consonant_gradation: bool
    consonant_gradation: ConsonantGradationAssessment
    target_form_register: str
    stage: str
    stage_rank: int
    is_anchor: bool

    def __post_init__(self) -> None:
        numeric = (
            self.pair_id,
            self.pair_lemma_id,
            self.lexeme_id,
            self.lexeme_form_id,
            self.learning_item_id,
            self.pair_rank,
            self.stage_rank,
        )
        if any(value <= 0 for value in numeric):
            raise ValueError("supply target stable IDs and rank must be positive")
        signed = (
            self.lane,
            self.content_policy_version,
            self.catalog_content_signature,
            self.projection_signature,
            self.ranking_policy_version,
            self.stage,
            self.lemma_type,
            self.part_of_speech,
            self.lexical_register,
            self.sense_gloss_ru,
            self.target_form_register,
        )
        if not all(value.strip() for value in signed):
            raise ValueError("supply target policy identity must not be empty")
        if self.has_consonant_gradation is not (
            self.consonant_gradation.status is ConsonantGradationStatus.PRESENT
        ):
            raise ValueError("supply target gradation flag disagrees with its assessment")

    @property
    def stable_key(self) -> tuple[int, int, str]:
        return self.pair_id, self.learning_item_id, self.content_policy_version
