"""Finite morphology vocabularies shared by catalog, prompts, and storage."""

from __future__ import annotations

from enum import Enum


class NumberBehavior(str, Enum):
    """Sense-level nominal number productivity, not a spelling-level property."""

    PRODUCTIVE_SINGULAR_AND_PLURAL = "productive_singular_and_plural"
    SINGULAR_DOMINANT = "singular_dominant"
    PLURAL_ONLY = "plural_only"
    NOT_APPLICABLE = "not_applicable"


class SlotApplicability(str, Enum):
    """Terminal linguistic result or retryable operational failure for one slot."""

    APPLICABLE = "applicable"
    NOT_APPLICABLE = "not_applicable"
    DEFECTIVE = "defective"
    RARE_BUT_VALID = "rare_but_valid"
    GENERATION_ERROR = "generation_error"


class ConsonantGradationStatus(str, Enum):
    """Full-paradigm consonant-gradation assessment."""

    PRESENT = "present"
    ABSENT = "absent"
    NOT_APPLICABLE = "not_applicable"
    GENERATION_ERROR = "generation_error"


class ConsonantGradationPolicy(str, Enum):
    """Catalog instruction for whether a lemma type has a paradigm to assess."""

    ASSESS_FULL_PARADIGM = "assess_full_paradigm"
    NOT_APPLICABLE = "not_applicable"


def validate_consonant_gradation_policy(
    *,
    policy: ConsonantGradationPolicy | str,
    status: ConsonantGradationStatus | str,
) -> None:
    """Reject stable gradation results that contradict the signed lemma-type policy."""
    parsed_policy = ConsonantGradationPolicy(policy)
    parsed_status = ConsonantGradationStatus(status)
    if parsed_status is ConsonantGradationStatus.GENERATION_ERROR:
        return
    if parsed_policy is ConsonantGradationPolicy.NOT_APPLICABLE:
        if parsed_status is not ConsonantGradationStatus.NOT_APPLICABLE:
            raise ValueError("non-inflecting lemma type requires not_applicable gradation")
        return
    if parsed_status is ConsonantGradationStatus.NOT_APPLICABLE:
        raise ValueError("inflecting lemma type requires a full-paradigm gradation assessment")


class FormSurfaceShape(str, Enum):
    SYNTHETIC = "synthetic"
    ANALYTIC = "analytic"


class FormRegister(str, Enum):
    STANDARD = "standard"
    GENERAL_SPOKEN = "general_spoken"
    INFORMAL = "informal"
    FORMAL = "formal"
    REGIONAL = "regional"


class FormComponentRole(str, Enum):
    LEXICAL = "lexical"
    AUXILIARY_FINITE = "auxiliary_finite"
    AUXILIARY_CONNEGATIVE = "auxiliary_connegative"
    AUXILIARY_PAST_PARTICIPLE = "auxiliary_past_participle"
    AUXILIARY_CONDITIONAL_CONNEGATIVE = "auxiliary_conditional_connegative"
    NEGATIVE_VERB = "negative_verb"
    LEXICAL_CONNEGATIVE = "lexical_connegative"
    LEXICAL_CONDITIONAL_CONNEGATIVE = "lexical_conditional_connegative"
    LEXICAL_PAST_PARTICIPLE = "lexical_past_participle"
    LEXICAL_PASSIVE_CONNEGATIVE = "lexical_passive_connegative"
    LEXICAL_PASSIVE_CONDITIONAL_CONNEGATIVE = "lexical_passive_conditional_connegative"
    LEXICAL_PASSIVE_PAST_PARTICIPLE = "lexical_passive_past_participle"


def enum_values(enum_type: type[Enum]) -> frozenset[str]:
    """Return the immutable wire vocabulary of a string-valued enum."""
    return frozenset(str(item.value) for item in enum_type)
