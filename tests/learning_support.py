"""Canonical stable-inventory helpers for learner and Telegram tests."""

from __future__ import annotations

from yki.core.models import InventoryCardContent, Mode
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication

from tests.shared_inventory_support import (
    form_metadata,
    lemma_type_resolution_json,
    lexeme_metadata,
)

DEFAULT_TOPIC = "greetings.basic_hello"


def make_card_content(
    *,
    phrase_fi: str,
    phrase_ru: str,
    dialogue_fi: str,
    dialogue_ru: str,
    exercise_prompt: str,
    correct_answer: str,
    grammar_note_standard: str = "Начальная форма: test",
    grammar_note_advanced: str = "Начальная форма: test\nЗначение: тестовое значение",
    hints: tuple[str, ...] = (),
) -> InventoryCardContent:
    return InventoryCardContent(
        phrase_fi=phrase_fi,
        phrase_ru=phrase_ru,
        dialogue_fi=dialogue_fi,
        dialogue_ru=dialogue_ru,
        exercise_type="rewrite",
        exercise_prompt=exercise_prompt,
        correct_answer=correct_answer,
        grammar_note_standard=grammar_note_standard,
        grammar_note_advanced=grammar_note_advanced,
        hints=hints,
    )


def card_content(
    label: str,
    *,
    answer: str | None = None,
    prompt: str | None = None,
) -> InventoryCardContent:
    expected = answer or label
    return make_card_content(
        phrase_fi=f"{label}!",
        phrase_ru=f"{label} по-русски",
        dialogue_fi=f"— {label}!\n— {label}!",
        dialogue_ru=f"— {label}!\n— {label}!",
        exercise_prompt=prompt or f"Напиши {label}.",
        correct_answer=expected,
        grammar_note_standard=f"Начальная форма: {label}",
        grammar_note_advanced=f"Начальная форма: {label}\nЗначение: тестовое значение",
        hints=(expected[:1],),
    )


def form_publication(
    form_id: int,
    *,
    anchor: bool,
    stage_rank: int,
) -> PairFormPublication:
    return PairFormPublication(
        lexeme_form_id=form_id,
        stage="core",
        stage_rank=stage_rank,
        priority_score=1.0 / stage_rank,
        evidence_status="catalog_prior",
        evidence_confidence=0.0,
        is_anchor=anchor,
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        evidence_fingerprint="none",
    )


async def publish_lemma(
    shared: SharedInventoryRepo,
    *,
    rank: int,
    lemma: str,
    topic_id: str = DEFAULT_TOPIC,
    mode: Mode = Mode.YKI,
    forms: tuple[tuple[str, str], ...] | None = None,
    ready_additional: bool = True,
    anchor_content: InventoryCardContent | None = None,
) -> tuple[int, ...]:
    pair = await shared.ensure_learning_pair(
        topic_id=topic_id,
        mode=mode,
        cefr_level="A1",
    )
    lexeme = await shared.upsert_lexeme(
        lemma=lemma,
        lemma_type="invariant",
        source="learner-test",
        **lexeme_metadata("invariant"),
    )
    form_specs = forms or (("base", lemma),)
    form_rows = [
        await shared.upsert_lexeme_form(
            lexeme_id=lexeme.id,
            slot_id=slot,
            surface_fi=surface,
            morph={"slot": slot},
            min_cefr="A1",
            catalog_content_signature="catalog-v3",
            **form_metadata(surface),
        )
        for slot, surface in form_specs
    ]
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=rank,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    published = await shared.publish_pair_lemma(
        pair_lemma_id=reserved.id,
        anchor_lexeme_form_id=form_rows[0].id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        forms=tuple(
            form_publication(form.id, anchor=index == 0, stage_rank=index + 1)
            for index, form in enumerate(form_rows)
        ),
        anchor_content=anchor_content or card_content(form_specs[0][1], answer=form_specs[0][1]),
    )
    item_ids: list[int] = []
    for index, (form, (_, surface)) in enumerate(zip(form_rows, form_specs, strict=True)):
        item_id = await shared.get_learning_item_id(
            pair_lemma_id=published.id,
            lexeme_form_id=form.id,
        )
        assert item_id is not None
        item_ids.append(item_id)
        if index and ready_additional:
            await shared.activate_card_version(
                learning_item_id=item_id,
                content=card_content(f"{lemma}-{form.slot_id}", answer=surface),
            )
    return tuple(item_ids)


async def publish_ranks(
    shared: SharedInventoryRepo,
    count: int,
    *,
    topic_id: str = DEFAULT_TOPIC,
    mode: Mode = Mode.YKI,
) -> list[tuple[int, ...]]:
    return [
        await publish_lemma(
            shared,
            rank=rank,
            lemma=f"lemma{rank}",
            topic_id=topic_id,
            mode=mode,
        )
        for rank in range(1, count + 1)
    ]
