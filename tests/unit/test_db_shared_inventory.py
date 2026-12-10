"""Unit tests for canonical shared inventory v11."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import replace

import aiosqlite
import pytest

from yki.core.models import InventoryCardContent, Mode
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.shared_inventory_migrations import SHARED_INVENTORY_SCHEMA_VERSION
from yki.db.types import PairFormPublication
from tests.learning_support import make_card_content
from tests.llm_support import make_lemma_type_output
from tests.shared_inventory_support import (
    form_metadata,
    lemma_type_resolution_json,
    lexeme_metadata,
)

EXPECTED_TABLES = {
    "schema_version",
    "lexemes",
    "lexeme_forms",
    "lexeme_slot_assessments",
    "learning_pairs",
    "pair_lemmas",
    "pair_form_items",
    "learning_items",
    "card_versions",
    "pair_supply_state",
    "active_learning_pairs",
    "pair_expansion_leases",
    "korp_lexeme_snapshots",
    "korp_surface_observations",
    "lemma_form_priorities",
}
LEGACY_TABLES = {
    "lemma_pool",
    "lemma_form_plan",
    "lemma_form_plan_meta",
    "korp_cache",
    "shared_cards",
    "topic_generation_progress",
}


@pytest.fixture
async def inventory(tmp_path):
    repo = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    yield repo
    await repo.close()


def _content(
    label: str = "v1",
    *,
    grammar_note_standard: str = "Начальная форма: hei",
    grammar_note_advanced: str = "Начальная форма: hei\nЗначение: привет",
) -> InventoryCardContent:
    return make_card_content(
        phrase_fi=f"Hei {label}",
        phrase_ru=f"Привет {label}",
        dialogue_fi=f"— Hei {label}\n— Hei",
        dialogue_ru=f"— Привет {label}\n— Привет",
        exercise_prompt=f"Sano: Hei {label}",
        correct_answer=f"Hei {label}",
        grammar_note_standard=grammar_note_standard,
        grammar_note_advanced=grammar_note_advanced,
        hints=("hei",),
    )


def _publication(form_id: int, *, anchor: bool, stage_rank: int) -> PairFormPublication:
    return PairFormPublication(
        lexeme_form_id=form_id,
        stage="core",
        stage_rank=stage_rank,
        priority_score=1.0 / stage_rank,
        evidence_status="catalog_prior",
        evidence_confidence=0.0,
        is_anchor=anchor,
        projection_signature="projection-a1-yki",
        ranking_policy_version="surface-only-word-v1",
        evidence_fingerprint="evidence-none",
    )


async def _create_published_lemma(
    repo: SharedInventoryRepo,
    *,
    rank: int = 1,
    lemma: str = "hei",
    lemma_type: str = "invariant",
    slot_surfaces: tuple[tuple[str, str], ...] = (("base", "hei"),),
    has_consonant_gradation: bool | None = None,
    lexical_register: str = "standard",
    mode: Mode = Mode.YKI,
    anchor_content: InventoryCardContent | None = None,
):
    pair = await repo.ensure_learning_pair(
        topic_id="greetings.basic_hello",
        mode=mode,
        cefr_level="A1",
    )
    lexeme = await repo.upsert_lexeme(
        lemma=lemma,
        lemma_type=lemma_type,
        source="test",
        lexical_register=lexical_register,
        **lexeme_metadata(
            lemma_type,
            has_consonant_gradation=bool(has_consonant_gradation),
        ),
    )
    forms = [
        await repo.upsert_lexeme_form(
            lexeme_id=lexeme.id,
            slot_id=slot_id,
            surface_fi=surface,
            morph={"form": slot_id},
            min_cefr="A1",
            catalog_content_signature="catalog-v3",
            **form_metadata(surface),
        )
        for slot_id, surface in slot_surfaces
    ]
    reserved = await repo.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=rank,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(
            lexeme,
            sense_gloss_ru=f"Тестовое значение: {lemma}",
        ),
    )
    published = await repo.publish_pair_lemma(
        pair_lemma_id=reserved.id,
        anchor_lexeme_form_id=forms[0].id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="surface-only-word-v1",
        forms=[
            _publication(form.id, anchor=index == 0, stage_rank=index + 1)
            for index, form in enumerate(forms)
        ],
        anchor_content=anchor_content or _content("published"),
    )
    item_ids = [
        await repo.get_learning_item_id(
            pair_lemma_id=published.id,
            lexeme_form_id=form.id,
        )
        for form in forms
    ]
    assert all(item_id is not None for item_id in item_ids)
    return pair, lexeme, forms, published, [int(item_id) for item_id in item_ids]


async def test_shared_v11_bootstrap_and_old_version_rejection(tmp_path):
    db_path = tmp_path / "shared_inventory.sqlite"
    repo = SharedInventoryRepo(db_path)
    db = await repo._ensure_db()
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ) as cursor:
        tables = {str(row[0]) for row in await cursor.fetchall()}
    assert tables == EXPECTED_TABLES
    assert tables.isdisjoint(LEGACY_TABLES)
    async with db.execute("PRAGMA table_info(card_versions)") as cursor:
        card_columns = {str(row[1]) for row in await cursor.fetchall()}
    assert {"grammar_note_standard", "grammar_note_advanced"} <= card_columns
    assert "grammar_note" not in card_columns
    async with db.execute("PRAGMA table_info(lexemes)") as cursor:
        lexeme_columns = {str(row[1]) for row in await cursor.fetchall()}
    assert "lexical_register" in lexeme_columns
    async with db.execute("SELECT version FROM schema_version") as cursor:
        assert int((await cursor.fetchone())[0]) == SHARED_INVENTORY_SCHEMA_VERSION
    await repo.close()

    old_path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(old_path)
    conn.executescript(
        "CREATE TABLE schema_version (version INTEGER PRIMARY KEY);"
        "INSERT INTO schema_version VALUES (10);"
    )
    conn.close()
    old_repo = SharedInventoryRepo(old_path)
    with pytest.raises(RuntimeError, match="Wipe shared_pool.sqlite"):
        await old_repo._ensure_db()


async def test_unversioned_populated_db_is_rejected(tmp_path):
    db_path = tmp_path / "shared_inventory.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE old_shared_cards (id INTEGER PRIMARY KEY)")
    conn.close()
    repo = SharedInventoryRepo(db_path)
    with pytest.raises(RuntimeError, match="unversioned.*Wipe shared_pool.sqlite"):
        await repo._ensure_db()
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
    finally:
        conn.close()
    assert tables == {"old_shared_cards"}


async def test_concurrent_fresh_shared_bootstrap_is_atomic(tmp_path):
    path = tmp_path / "concurrent-shared.sqlite"
    first = SharedInventoryRepo(path)
    second = SharedInventoryRepo(path)
    try:
        first_db, second_db = await asyncio.gather(first._ensure_db(), second._ensure_db())
        for db in (first_db, second_db):
            async with db.execute("SELECT version FROM schema_version") as cursor:
                assert int((await cursor.fetchone())[0]) == SHARED_INVENTORY_SCHEMA_VERSION
            async with db.execute("PRAGMA integrity_check") as cursor:
                assert str((await cursor.fetchone())[0]) == "ok"
    finally:
        await first.close()
        await second.close()


async def test_foreign_keys_enabled_and_integrity_clean(inventory):
    db = await inventory._ensure_db()
    async with db.execute("PRAGMA foreign_keys") as cursor:
        assert int((await cursor.fetchone())[0]) == 1
    async with db.execute("PRAGMA foreign_key_check") as cursor:
        assert await cursor.fetchall() == []
    async with db.execute("PRAGMA integrity_check") as cursor:
        assert str((await cursor.fetchone())[0]) == "ok"


async def test_stable_lexeme_and_form_upsert_ids(inventory):
    lexeme_a = await inventory.upsert_lexeme(
        lemma=" Käsi ",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    lexeme_b = await inventory.upsert_lexeme(
        lemma="käsi",
        lemma_type="noun_countable",
        source="other",
        **lexeme_metadata("noun_countable"),
    )
    assert lexeme_a.id == lexeme_b.id

    form_a = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme_a.id,
        slot_id="nom_sg",
        surface_fi="käsi",
        morph={"case": "nom", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("käsi"),
    )
    form_b = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme_a.id,
        slot_id="nom_sg",
        surface_fi="KÄSI",
        morph={"case": "nom", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("KÄSI"),
    )
    assert form_a.id == form_b.id
    assert form_b.normalized_surface == "käsi"


async def test_stable_lexeme_upsert_rejects_unknown_lexical_register(inventory):
    with pytest.raises(ValueError, match="invalid lexical register"):
        await inventory.upsert_lexeme(
            lemma="moi",
            lemma_type="invariant",
            lexical_register="unknown",
            source="test",
            **lexeme_metadata("invariant"),
        )

    db = await inventory._ensure_db()
    async with db.execute("SELECT COUNT(*) FROM lexemes") as cursor:
        assert int((await cursor.fetchone())[0]) == 0


async def test_new_lexeme_form_insert_preserves_exact_identity(inventory):
    lexeme = await inventory.upsert_lexeme(
        lemma="mennä",
        lemma_type="verb_full",
        source="test",
        **lexeme_metadata("verb_full"),
    )
    form = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="neg_present_3sg",
        variant_key="colloquial",
        language_register="general_spoken",
        surface_fi="ei mee",
        morph={"mood": "indicative", "polarity": "negative"},
        surface_shape="analytic",
        components=[
            {"role": "negative_verb", "text_fi": "ei"},
            {"role": "lexical_connegative", "text_fi": "mee"},
        ],
        variant_evidence={"source": "spoken_corpus", "count": 17},
        min_cefr="A2",
        catalog_content_signature="catalog-exact-identity",
    )

    assert form.lexeme_id == lexeme.id
    assert form.slot_id == "neg_present_3sg"
    assert form.surface_fi == "ei mee"
    assert form.normalized_surface == "ei mee"
    assert form.morph == {"mood": "indicative", "polarity": "negative"}
    assert form.surface_shape == "analytic"
    assert form.variant_key == "colloquial"
    assert form.language_register == "general_spoken"
    assert form.components == (
        {"role": "negative_verb", "text_fi": "ei"},
        {"role": "lexical_connegative", "text_fi": "mee"},
    )
    assert form.variant_evidence == {"count": 17, "source": "spoken_corpus"}
    assert form.min_cefr == "A2"
    assert form.catalog_content_signature == "catalog-exact-identity"


async def test_duplicate_normalized_surface_in_distinct_slots_is_valid(inventory):
    lexeme = await inventory.upsert_lexeme(
        lemma="nainen",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    nominative = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="nom_sg",
        surface_fi="nainen",
        morph={"case": "nom", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("nainen"),
    )
    synthetic_same_surface = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="citation_variant",
        surface_fi="NAINEN",
        morph={"case": "citation"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("NAINEN"),
    )
    assert nominative.id != synthetic_same_surface.id
    assert nominative.normalized_surface == synthetic_same_surface.normalized_surface


async def test_reserved_rank_can_replace_unpublished_candidate(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.one", mode=Mode.YKI, cefr_level="A1"
    )
    first = await inventory.upsert_lexeme(
        lemma="ensimmäinen",
        lemma_type="adjective_non_comparable",
        source="test",
        **lexeme_metadata("adjective_non_comparable"),
    )
    second = await inventory.upsert_lexeme(
        lemma="toinen",
        lemma_type="adjective_non_comparable",
        source="test",
        **lexeme_metadata("adjective_non_comparable"),
    )
    original = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=first.id,
        lemma_type_resolution_json=lemma_type_resolution_json(first),
    )
    replacement = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=second.id,
        lemma_type_resolution_json=lemma_type_resolution_json(second),
    )
    assert replacement.id == original.id
    assert replacement.lexeme_id == second.id
    assert replacement.state == "reserved"


async def test_reserved_rank_freezes_lexeme_metadata_checkpoint(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.reserved-metadata",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    lexeme = await inventory.upsert_lexeme(
        lemma="kauppa",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    matching_checkpoint = lemma_type_resolution_json(lexeme)
    mismatched_checkpoint = lemma_type_resolution_json(
        lexeme,
        overrides={"number_behavior_evidence": "Conflicting evidence."},
    )
    with pytest.raises(ValueError, match="checkpoint disagrees with current lexeme"):
        await inventory.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=1,
            lexeme_id=lexeme.id,
            lemma_type_resolution_json=mismatched_checkpoint,
        )
    with pytest.raises(ValueError, match="checkpoint disagrees with lexical register"):
        await inventory.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=1,
            lexeme_id=lexeme.id,
            lemma_type_resolution_json=matching_checkpoint,
            expected_lexical_register="general_spoken",
        )
    reserved = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=matching_checkpoint,
    )
    assert reserved.lemma_type_resolution_json == matching_checkpoint

    db = await inventory._ensure_db()
    with pytest.raises(sqlite3.IntegrityError, match="referenced lexeme metadata"):
        await db.execute(
            "UPDATE lexemes SET number_behavior_evidence = 'drift' WHERE id = ?",
            (lexeme.id,),
        )
    await db.rollback()


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("sense_gloss_ru", None),
        ("sense_gloss_ru", " "),
        ("register_evidence", None),
        ("register_evidence", " "),
        ("number_behavior_evidence", None),
        ("number_behavior_evidence", " "),
        ("classification_evidence", None),
        ("classification_evidence", " "),
    ],
)
async def test_reservation_rejects_missing_or_blank_sense_and_evidence(
    inventory,
    field,
    replacement,
):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.invalid-resolution",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    lexeme = await inventory.upsert_lexeme(
        lemma="kauppa",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    checkpoint = json.loads(lemma_type_resolution_json(lexeme))
    if replacement is None:
        checkpoint.pop(field)
    else:
        checkpoint[field] = replacement

    with pytest.raises(ValueError):
        await inventory.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=1,
            lexeme_id=lexeme.id,
            lemma_type_resolution_json=json.dumps(checkpoint, ensure_ascii=False),
        )


async def test_exact_resolution_checkpoint_hydrates_sense(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.resolution-sense",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    lexeme = await inventory.upsert_lexeme(
        lemma="kauppa",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    form = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="nom_sg",
        surface_fi="kauppa",
        morph={"case": "nom", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("kauppa"),
    )
    expected_sense = "магазин в контексте покупок"
    checkpoint = lemma_type_resolution_json(
        lexeme,
        sense_gloss_ru=expected_sense,
    )
    reserved = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=checkpoint,
    )
    prepared = await inventory.prepare_pair_projection(
        pair_lemma_id=reserved.id,
        forms=(_publication(form.id, anchor=True, stage_rank=1),),
    )

    target = await inventory.hydrate_supply_target_for_item(
        learning_item_id=prepared[0].learning_item_id,
        lane="anchor",
        content_policy_version="test-policy",
    )

    assert target.sense_gloss_ru == expected_sense
    assert reserved.lemma_type_resolution_json == checkpoint


async def test_atomic_pair_publication_and_published_identity_immutable(inventory):
    pair, lexeme, forms, published, item_ids = await _create_published_lemma(
        inventory,
        slot_surfaces=(("nom_sg", "käsi"), ("gen_sg", "käden")),
        lemma="käsi",
    )
    assert published.state == "published"
    assert published.anchor_lexeme_form_id == forms[0].id
    assert len(set(item_ids)) == 2

    replayed = await inventory.publish_pair_lemma(
        pair_lemma_id=published.id,
        anchor_lexeme_form_id=forms[0].id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="surface-only-word-v1",
        forms=[
            _publication(form.id, anchor=index == 0, stage_rank=index + 1)
            for index, form in enumerate(forms)
        ],
        anchor_content=_content("published"),
    )
    assert replayed == published
    with pytest.raises(ValueError, match="different content"):
        await inventory.publish_pair_lemma(
            pair_lemma_id=published.id,
            anchor_lexeme_form_id=forms[0].id,
            catalog_content_signature="catalog-v3",
            projection_signature="projection-a1-yki",
            ranking_policy_version="surface-only-word-v1",
            forms=[
                _publication(form.id, anchor=index == 0, stage_rank=index + 1)
                for index, form in enumerate(forms)
            ],
            anchor_content=_content("conflicting-replay"),
        )

    other = await inventory.upsert_lexeme(
        lemma="jalka",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    with pytest.raises(ValueError, match="immutable"):
        await inventory.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=published.learning_rank,
            lexeme_id=other.id,
            lemma_type_resolution_json=lemma_type_resolution_json(other),
        )
    converged = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id=forms[0].slot_id,
        surface_fi="changed",
        morph=forms[0].morph,
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("changed"),
    )
    assert converged.id == forms[0].id
    assert converged.surface_fi == forms[0].surface_fi

    db = await inventory._ensure_db()
    with pytest.raises(sqlite3.IntegrityError, match="published lexeme form identity"):
        await db.execute(
            "UPDATE lexeme_forms SET surface_fi = 'changed' WHERE id = ?",
            (forms[0].id,),
        )
    await db.rollback()


async def test_grammar_notes_remain_distinct_across_publish_and_hydration(inventory):
    standard_note = "STANDARD_ONLY_SENTINEL"
    advanced_note = "ADVANCED_ONLY_SENTINEL"
    content = _content(
        "note-sentinels",
        grammar_note_standard=standard_note,
        grammar_note_advanced=advanced_note,
    )
    pair, _, _, _, item_ids = await _create_published_lemma(
        inventory,
        anchor_content=content,
    )
    item_id = item_ids[0]

    active = (await inventory.hydrate_items([item_id]))[item_id]
    pinned = (await inventory.hydrate_card_versions([active.card_version_id]))[
        active.card_version_id
    ]
    by_pair = next(card for card in await inventory.hydrate_pairs([pair.id]) if card.is_anchor)
    schedulable = next(
        candidate
        for candidate in await inventory.hydrate_schedulable_candidates([pair.id])
        if candidate.learning_item_id == item_id
    )

    for hydrated in (active.content, pinned.content, by_pair.content, schedulable.content):
        assert hydrated is not None
        assert hydrated.grammar_note_standard == standard_note
        assert hydrated.grammar_note_advanced == advanced_note


async def test_publication_rejects_catalog_drift_and_incomplete_content(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.signature", mode=Mode.YKI, cefr_level="A1"
    )
    lexeme = await inventory.upsert_lexeme(
        lemma="moi",
        lemma_type="invariant",
        source="test",
        **lexeme_metadata("invariant"),
    )
    form = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="base",
        surface_fi="moi",
        morph={},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("moi"),
    )
    reserved = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    publication = [_publication(form.id, anchor=True, stage_rank=1)]

    with pytest.raises(ValueError, match="catalog content signature"):
        await inventory.publish_pair_lemma(
            pair_lemma_id=reserved.id,
            anchor_lexeme_form_id=form.id,
            catalog_content_signature="catalog-other",
            projection_signature="projection-a1-yki",
            ranking_policy_version="surface-only-word-v1",
            forms=publication,
            anchor_content=_content(),
        )
    with pytest.raises(ValueError, match="required learning phase"):
        await inventory.publish_pair_lemma(
            pair_lemma_id=reserved.id,
            anchor_lexeme_form_id=form.id,
            catalog_content_signature="catalog-v3",
            projection_signature="projection-a1-yki",
            ranking_policy_version="surface-only-word-v1",
            forms=publication,
            anchor_content=replace(
                _content(),
                exercise_prompt="  ",
            ),
        )

    assert (await inventory.get_pair_lemma(reserved.id)).state == "reserved"


async def test_consonant_gradation_metadata_is_hydrated_and_frozen(inventory):
    _, lexeme, _, _, item_ids = await _create_published_lemma(
        inventory,
        lemma="kauppa",
        lemma_type="noun_countable",
        has_consonant_gradation=True,
    )

    hydrated = await inventory.hydrate_items(item_ids)
    target = await inventory.hydrate_supply_target_for_item(
        learning_item_id=item_ids[0],
        lane="demand",
        content_policy_version="learning-unit-v2",
    )

    assert hydrated[item_ids[0]].has_consonant_gradation is True
    assert target.lemma_type == "noun_countable"
    assert target.part_of_speech == "noun"
    assert target.lexical_register == "standard"
    assert target.has_consonant_gradation is True
    assert target.target_form_register == "standard"
    assert (await inventory.get_lexeme(lexeme.id)).has_consonant_gradation is True
    converged = await inventory.upsert_lexeme(
        lemma="kauppa",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable", has_consonant_gradation=False),
    )
    assert converged.id == lexeme.id
    assert converged.gradation_status == "present"


async def test_supply_target_hydrates_lexical_register_independently_from_form(inventory):
    _, _, _, _, item_ids = await _create_published_lemma(
        inventory,
        lemma="moi",
        lexical_register="general_spoken",
        mode=Mode.REAL_LIFE,
    )

    target = await inventory.hydrate_supply_target_for_item(
        learning_item_id=item_ids[0],
        lane="demand",
        content_policy_version="learning-unit-v2",
    )

    assert target.lexical_register == "general_spoken"
    assert target.target_form_register == "standard"


async def test_published_slot_assessment_converges_without_trigger_error(inventory):
    _, lexeme, _, _, _ = await _create_published_lemma(inventory, lemma="tuttu")
    await inventory.upsert_lexeme_slot_assessment(
        lexeme_id=lexeme.id,
        slot_id="base",
        applicability="applicable",
        applicability_evidence="First signed assessment.",
        catalog_content_signature="catalog-v3",
    )

    await inventory.upsert_lexeme_slot_assessment(
        lexeme_id=lexeme.id,
        slot_id="base",
        applicability="defective",
        applicability_evidence="Conflicting later assessment.",
        catalog_content_signature="catalog-v3",
    )

    db = await inventory._ensure_db()
    async with db.execute(
        """SELECT applicability, applicability_evidence
           FROM lexeme_slot_assessments
           WHERE lexeme_id = ? AND slot_id = 'base'""",
        (lexeme.id,),
    ) as cursor:
        row = await cursor.fetchone()
    assert tuple(row) == ("applicable", "First signed assessment.")


async def test_database_enforces_published_identity_and_card_history(inventory):
    _, lexeme, _, _, item_ids = await _create_published_lemma(inventory)
    item_id = item_ids[0]
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT id, content_version FROM card_versions "
        "WHERE learning_item_id = ? AND state = 'active'",
        (item_id,),
    ) as cursor:
        active = await cursor.fetchone()
    assert active is not None

    mutations = (
        (
            "UPDATE lexemes SET lemma_normalized = 'retargeted' WHERE id = ?",
            (lexeme.id,),
            "lexeme identity is immutable",
        ),
        (
            "DELETE FROM learning_items WHERE id = ?",
            (item_id,),
            "published learning item identity is immutable",
        ),
        (
            "UPDATE card_versions SET phrase_fi = 'rewritten' WHERE id = ?",
            (int(active["id"]),),
            "card version content is immutable",
        ),
        (
            "UPDATE card_versions SET grammar_note_standard = 'rewritten' WHERE id = ?",
            (int(active["id"]),),
            "card version content is immutable",
        ),
        (
            "UPDATE card_versions SET grammar_note_advanced = 'rewritten' WHERE id = ?",
            (int(active["id"]),),
            "card version content is immutable",
        ),
        (
            "UPDATE card_versions SET state = 'candidate', activated_at = NULL WHERE id = ?",
            (int(active["id"]),),
            "invalid card version state transition",
        ),
        (
            "UPDATE learning_items SET availability_state = 'quarantined' WHERE id = ?",
            (item_id,),
            "quarantined learning item cannot retain active content",
        ),
    )
    for sql, params, message in mutations:
        with pytest.raises(sqlite3.IntegrityError, match=message):
            await db.execute(sql, params)
        await db.rollback()

    content = _content("non-monotonic")
    with pytest.raises(sqlite3.IntegrityError, match="next monotonic value"):
        await db.execute(
            """INSERT INTO card_versions (
                       learning_item_id, content_version, state, phrase_fi, phrase_ru,
                       grammar_note_standard, grammar_note_advanced,
                       dialogue_fi, dialogue_ru, exercise_type,
                       exercise_prompt, correct_answer, hints_json
                   ) VALUES (?, ?, 'candidate', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                item_id,
                int(active["content_version"]) + 2,
                content.phrase_fi,
                content.phrase_ru,
                content.grammar_note_standard,
                content.grammar_note_advanced,
                content.dialogue_fi,
                content.dialogue_ru,
                content.exercise_type,
                content.exercise_prompt,
                content.correct_answer,
                json.dumps(list(content.hints)),
            ),
        )
    await db.rollback()


async def test_prepared_publication_validates_every_form_catalog_signature(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.prepared-signature",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    lexeme = await inventory.upsert_lexeme(
        lemma="käsi",
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )
    anchor = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="nom_sg",
        surface_fi="käsi",
        morph={"case": "nom", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("käsi"),
    )
    secondary = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="gen_sg",
        surface_fi="käden",
        morph={"case": "gen", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("käden"),
    )
    reserved = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    prepared = await inventory.prepare_pair_projection(
        pair_lemma_id=reserved.id,
        forms=(
            _publication(anchor.id, anchor=True, stage_rank=1),
            _publication(secondary.id, anchor=False, stage_rank=2),
        ),
    )
    anchor_item = next(item for item in prepared if item.is_anchor)
    await inventory.activate_card_version(
        learning_item_id=anchor_item.learning_item_id,
        content=_content("prepared"),
    )
    await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="gen_sg",
        surface_fi="käden",
        morph={"case": "gen", "number": "sg"},
        min_cefr="A1",
        catalog_content_signature="catalog-drifted",
        **form_metadata("käden"),
    )

    with pytest.raises(ValueError, match="catalog signature mismatch"):
        await inventory.publish_prepared_pair_lemma(
            pair_lemma_id=reserved.id,
            anchor_lexeme_form_id=anchor.id,
            catalog_content_signature="catalog-v3",
            projection_signature="projection-a1-yki",
            ranking_policy_version="surface-only-word-v1",
        )

    assert (await inventory.get_pair_lemma(reserved.id)).state == "reserved"


async def test_failed_publication_rolls_back_all_drafts(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="topic.atomic", mode=Mode.YKI, cefr_level="A1"
    )
    lexeme = await inventory.upsert_lexeme(
        lemma="olla",
        lemma_type="verb_full",
        source="test",
        **lexeme_metadata("verb_full"),
    )
    form = await inventory.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="inf1_basic",
        surface_fi="olla",
        morph={"infinitive": "1"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("olla"),
    )
    reserved = await inventory.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    duplicated = [
        _publication(form.id, anchor=True, stage_rank=1),
        _publication(form.id, anchor=False, stage_rank=2),
    ]
    with pytest.raises(ValueError, match="form IDs must be unique"):
        await inventory.publish_pair_lemma(
            pair_lemma_id=reserved.id,
            anchor_lexeme_form_id=form.id,
            catalog_content_signature="catalog-v3",
            projection_signature="projection-a1-yki",
            ranking_policy_version="surface-only-word-v1",
            forms=duplicated,
            anchor_content=_content("invalid"),
        )
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT COUNT(*) FROM pair_form_items WHERE pair_lemma_id = ?", (reserved.id,)
    ) as cursor:
        assert int((await cursor.fetchone())[0]) == 0


async def test_active_card_version_swap_preserves_learning_item(inventory):
    pair, _, _, _, item_ids = await _create_published_lemma(inventory)
    item_id = item_ids[0]
    first_version = await inventory.activate_card_version(
        learning_item_id=item_id,
        content=_content("v1"),
    )
    second_version = await inventory.activate_card_version(
        learning_item_id=item_id,
        content=_content("v2"),
    )
    assert first_version != second_version
    cards = await inventory.hydrate_items([item_id])
    assert cards[item_id].learning_item_id == item_id
    assert cards[item_id].content_version == 3
    assert cards[item_id].content.phrase_fi == "Hei v2"
    state = await inventory.get_pair_supply_state(pair.id)
    assert state.ready_anchor_frontier == 1

    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT state, COUNT(*) AS count FROM card_versions "
        "WHERE learning_item_id = ? GROUP BY state",
        (item_id,),
    ) as cursor:
        counts = {str(row["state"]): int(row["count"]) for row in await cursor.fetchall()}
    assert counts == {"active": 1, "superseded": 2}


async def test_work_owned_candidate_replay_rejects_conflicting_content(inventory):
    _, _, _, _, item_ids = await _create_published_lemma(inventory)
    item_id = item_ids[0]
    standard_note = "CANDIDATE_STANDARD_SENTINEL"
    advanced_note = "CANDIDATE_ADVANCED_SENTINEL"
    content = _content(
        "candidate",
        grammar_note_standard=standard_note,
        grammar_note_advanced=advanced_note,
    )
    first = await inventory.save_candidate_card_version(
        learning_item_id=item_id,
        source_work_id=77,
        content=content,
        quality={"validated": True},
        provenance={"work": 77},
    )
    replay = await inventory.save_candidate_card_version(
        learning_item_id=item_id,
        source_work_id=77,
        content=content,
        quality={"validated": True},
        provenance={"work": 77},
    )
    assert replay == first

    conflicting_notes = (
        _content(
            "candidate",
            grammar_note_standard="CHANGED_STANDARD_ONLY",
            grammar_note_advanced=advanced_note,
        ),
        _content(
            "candidate",
            grammar_note_standard=standard_note,
            grammar_note_advanced="CHANGED_ADVANCED_ONLY",
        ),
    )
    for conflicting in conflicting_notes:
        with pytest.raises(ValueError, match="different content"):
            await inventory.save_candidate_card_version(
                learning_item_id=item_id,
                source_work_id=77,
                content=conflicting,
                quality={"validated": True},
                provenance={"work": 77},
            )

    await inventory.activate_candidate_card_version(first)
    active = (await inventory.hydrate_items([item_id]))[item_id]
    assert active.card_version_id == first
    assert active.content.grammar_note_standard == standard_note
    assert active.content.grammar_note_advanced == advanced_note


async def test_hwm_is_monotonic_and_frontier_stops_at_gap(inventory):
    pair, _, _, _, rank_one_items = await _create_published_lemma(inventory, rank=1)
    await inventory.activate_card_version(
        learning_item_id=rank_one_items[0], content=_content("rank1")
    )
    _, _, _, _, rank_three_items = await _create_published_lemma(
        inventory,
        rank=3,
        lemma="terve",
    )
    await inventory.activate_card_version(
        learning_item_id=rank_three_items[0], content=_content("rank3")
    )
    assert await inventory.recompute_ready_anchor_frontier(pair.id) == 1
    assert await inventory.advance_requested_high_watermark(pair.id, 8) == 8
    assert await inventory.advance_requested_high_watermark(pair.id, 3) == 8


async def test_quarantine_makes_frontier_truthful(inventory):
    pair, _, _, _, first_items = await _create_published_lemma(inventory, rank=1)
    await inventory.activate_card_version(
        learning_item_id=first_items[0], content=_content("rank1")
    )
    _, _, _, _, second_items = await _create_published_lemma(inventory, rank=2, lemma="moi")
    await inventory.activate_card_version(
        learning_item_id=second_items[0], content=_content("rank2")
    )
    assert (await inventory.get_pair_supply_state(pair.id)).ready_anchor_frontier == 2
    assert await inventory.quarantine_active_card(first_items[0]) is True
    assert (await inventory.get_pair_supply_state(pair.id)).ready_anchor_frontier == 0
    assert await inventory.hydrate_items(first_items) == {}


async def test_set_oriented_inventory_hydration(inventory):
    pair, _, _, _, item_ids = await _create_published_lemma(
        inventory,
        slot_surfaces=(("nom_sg", "käsi"), ("gen_sg", "käden")),
        lemma="käsi",
    )
    for index, item_id in enumerate(item_ids, start=1):
        await inventory.activate_card_version(
            learning_item_id=item_id,
            content=_content(f"item{index}"),
        )
    hydrated = await inventory.hydrate_items([item_ids[1], item_ids[0], item_ids[1]])
    assert set(hydrated) == set(item_ids)
    by_pair = await inventory.hydrate_pairs([pair.id])
    assert [card.slot_id for card in by_pair] == ["nom_sg", "gen_sg"]


async def test_database_rejects_cross_identity_foreign_keys(inventory):
    db = await inventory._ensure_db()
    orphan_checkpoint = make_lemma_type_output(
        "invariant",
        lemma="missing",
    ).model_dump_json()
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute(
            "INSERT INTO pair_lemmas "
            "(pair_id, learning_rank, lexeme_id, state, lemma_type_resolution_json) "
            "VALUES (999, 1, 999, 'reserved', ?)",
            (orphan_checkpoint,),
        )
    await db.rollback()
