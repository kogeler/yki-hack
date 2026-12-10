"""Integration tests for canonical shared inventory across repository instances."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from yki.core.models import InventoryCardContent, Mode
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication
from tests.learning_support import make_card_content
from tests.shared_inventory_support import (
    form_metadata,
    lemma_type_resolution_json,
    lexeme_metadata,
)


def _content(label: str) -> InventoryCardContent:
    return make_card_content(
        phrase_fi=f"Hei {label}",
        phrase_ru=f"Привет {label}",
        dialogue_fi=f"— Hei {label}\n— Hei",
        dialogue_ru=f"— Привет {label}\n— Привет",
        exercise_prompt=f"Sano {label}",
        correct_answer=f"Hei {label}",
    )


def _publication(form_id: int) -> PairFormPublication:
    return PairFormPublication(
        lexeme_form_id=form_id,
        stage="core",
        stage_rank=1,
        priority_score=1.0,
        evidence_status="catalog_prior",
        evidence_confidence=0.0,
        is_anchor=True,
        projection_signature="projection-a1-yki",
        ranking_policy_version="surface-only-word-v1",
        evidence_fingerprint="none",
    )


async def _published_anchor(repo: SharedInventoryRepo) -> tuple[int, int, int]:
    pair = await repo.ensure_learning_pair(
        topic_id="greetings.basic_hello",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    lexeme = await repo.upsert_lexeme(
        lemma="hei",
        lemma_type="invariant",
        source="integration",
        **lexeme_metadata("invariant"),
    )
    form = await repo.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="base",
        surface_fi="hei",
        morph={"form": "base"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("hei"),
    )
    reserved = await repo.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    published = await repo.publish_pair_lemma(
        pair_lemma_id=reserved.id,
        anchor_lexeme_form_id=form.id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="surface-only-word-v1",
        forms=[_publication(form.id)],
        anchor_content=_content("published"),
    )
    item_id = await repo.get_learning_item_id(
        pair_lemma_id=published.id,
        lexeme_form_id=form.id,
    )
    assert item_id is not None
    return pair.id, published.id, item_id


async def test_two_repository_instances_converge_on_stable_ids(tmp_path):
    path = tmp_path / "shared_inventory.sqlite"
    first = SharedInventoryRepo(path)
    second = SharedInventoryRepo(path)
    try:
        left, right = await asyncio.gather(
            first.upsert_lexeme(
                lemma="käsi",
                lemma_type="noun_countable",
                source="left",
                **lexeme_metadata("noun_countable"),
            ),
            second.upsert_lexeme(
                lemma="KÄSI",
                lemma_type="noun_countable",
                source="right",
                **lexeme_metadata("noun_countable"),
            ),
        )
        assert left.id == right.id

        left_form, right_form = await asyncio.gather(
            first.upsert_lexeme_form(
                lexeme_id=left.id,
                slot_id="nom_sg",
                surface_fi="käsi",
                morph={"case": "nom", "number": "sg"},
                min_cefr="A1",
                catalog_content_signature="catalog-v3",
                **form_metadata("käsi"),
            ),
            second.upsert_lexeme_form(
                lexeme_id=right.id,
                slot_id="nom_sg",
                surface_fi="käsi",
                morph={"number": "sg", "case": "nom"},
                min_cefr="A1",
                catalog_content_signature="catalog-v3",
                **form_metadata("käsi"),
            ),
        )
        assert left_form.id == right_form.id
    finally:
        await first.close()
        await second.close()


async def test_concurrent_rank_reservation_keeps_one_stable_row(tmp_path):
    path = tmp_path / "shared_inventory.sqlite"
    first = SharedInventoryRepo(path)
    second = SharedInventoryRepo(path)
    try:
        pair = await first.ensure_learning_pair(
            topic_id="topic.concurrent",
            mode=Mode.YKI,
            cefr_level="A1",
        )
        lemma_a = await first.upsert_lexeme(
            lemma="hei",
            lemma_type="invariant",
            source="test",
            **lexeme_metadata("invariant"),
        )
        lemma_b = await first.upsert_lexeme(
            lemma="moi",
            lemma_type="invariant",
            source="test",
            **lexeme_metadata("invariant"),
        )
        left, right = await asyncio.gather(
            first.reserve_pair_rank(
                pair_id=pair.id,
                learning_rank=1,
                lexeme_id=lemma_a.id,
                lemma_type_resolution_json=lemma_type_resolution_json(lemma_a),
            ),
            second.reserve_pair_rank(
                pair_id=pair.id,
                learning_rank=1,
                lexeme_id=lemma_b.id,
                lemma_type_resolution_json=lemma_type_resolution_json(lemma_b),
            ),
        )
        assert left.id == right.id
        db = await first._ensure_db()
        async with db.execute(
            "SELECT COUNT(*) FROM pair_lemmas WHERE pair_id = ? AND learning_rank = 1",
            (pair.id,),
        ) as cursor:
            assert int((await cursor.fetchone())[0]) == 1
    finally:
        await first.close()
        await second.close()


async def test_concurrent_pairs_reuse_one_exact_lemma_type_checkpoint(tmp_path):
    path = tmp_path / "shared_inventory.sqlite"
    first = SharedInventoryRepo(path)
    second = SharedInventoryRepo(path)
    try:
        left_pair = await first.ensure_learning_pair(
            topic_id="topic.checkpoint-left",
            mode=Mode.YKI,
            cefr_level="A1",
        )
        right_pair = await first.ensure_learning_pair(
            topic_id="topic.checkpoint-right",
            mode=Mode.YKI,
            cefr_level="A1",
        )
        lexeme = await first.upsert_lexeme(
            lemma="kauppa",
            lemma_type="noun_countable",
            source="test",
            **lexeme_metadata("noun_countable"),
        )
        left_checkpoint = lemma_type_resolution_json(
            lexeme,
            sense_gloss_ru="первое значение",
            register_evidence="Первое свидетельство регистра.",
            confidence=0.9,
        )
        right_checkpoint = lemma_type_resolution_json(
            lexeme,
            sense_gloss_ru="второе значение",
            register_evidence="Второе свидетельство регистра.",
            confidence=0.1,
        )

        left, right = await asyncio.gather(
            first.reserve_pair_rank(
                pair_id=left_pair.id,
                learning_rank=1,
                lexeme_id=lexeme.id,
                lemma_type_resolution_json=left_checkpoint,
            ),
            second.reserve_pair_rank(
                pair_id=right_pair.id,
                learning_rank=1,
                lexeme_id=lexeme.id,
                lemma_type_resolution_json=right_checkpoint,
            ),
        )

        assert left.lemma_type_resolution_json == right.lemma_type_resolution_json
        assert left.lemma_type_resolution_json in {left_checkpoint, right_checkpoint}
        assert (
            await first.get_canonical_lemma_type_resolution_json(lexeme.id)
            == left.lemma_type_resolution_json
        )

        canonical_row, later_row = sorted((left, right), key=lambda row: row.id)
        canonical_checkpoint = canonical_row.lemma_type_resolution_json
        drift_checkpoint = (
            right_checkpoint if canonical_checkpoint == left_checkpoint else left_checkpoint
        )
        db = await first._ensure_db()
        with pytest.raises(sqlite3.IntegrityError, match="type checkpoint is immutable"):
            await db.execute(
                "UPDATE pair_lemmas SET lemma_type_resolution_json = ? WHERE id = ?",
                (drift_checkpoint, later_row.id),
            )
        await db.rollback()
        await first.record_reserved_pair_failure(canonical_row.id, failure_code="retry")
        assert (
            await first.get_canonical_lemma_type_resolution_json(lexeme.id) == canonical_checkpoint
        )
    finally:
        await first.close()
        await second.close()


async def test_concurrent_content_activation_has_one_active_version(tmp_path):
    path = tmp_path / "shared_inventory.sqlite"
    first = SharedInventoryRepo(path)
    second = SharedInventoryRepo(path)
    try:
        _, _, item_id = await _published_anchor(first)
        version_ids = await asyncio.gather(
            first.activate_card_version(
                learning_item_id=item_id,
                content=_content("left"),
            ),
            second.activate_card_version(
                learning_item_id=item_id,
                content=_content("right"),
            ),
        )
        assert len(set(version_ids)) == 2
        db = await first._ensure_db()
        async with db.execute(
            "SELECT state, COUNT(*) FROM card_versions WHERE learning_item_id = ? GROUP BY state",
            (item_id,),
        ) as cursor:
            counts = {str(row[0]): int(row[1]) for row in await cursor.fetchall()}
        assert counts == {"active": 1, "superseded": 2}
        assert len(await second.hydrate_items([item_id])) == 1
    finally:
        await first.close()
        await second.close()


async def test_frontier_and_inventory_survive_repository_restart(tmp_path):
    path = tmp_path / "shared_inventory.sqlite"
    first = SharedInventoryRepo(path)
    pair_id, _, item_id = await _published_anchor(first)
    await first.activate_card_version(
        learning_item_id=item_id,
        content=_content("persisted"),
    )
    await first.advance_requested_high_watermark(pair_id, 5)
    await first.close()

    restarted = SharedInventoryRepo(path)
    try:
        state = await restarted.get_pair_supply_state(pair_id)
        assert state.requested_lemma_high_watermark == 5
        assert state.ready_anchor_frontier == 1
        card = (await restarted.hydrate_items([item_id]))[item_id]
        assert card.content.phrase_fi == "Hei persisted"
    finally:
        await restarted.close()


async def test_obsolete_and_unversioned_databases_fail_without_mutation(tmp_path):
    for name, setup_sql in (
        (
            "obsolete.sqlite",
            "CREATE TABLE schema_version (version INTEGER PRIMARY KEY);"
            "INSERT INTO schema_version VALUES (6);",
        ),
        ("unversioned.sqlite", "CREATE TABLE shared_cards (id INTEGER PRIMARY KEY);"),
    ):
        path = tmp_path / name
        conn = sqlite3.connect(path)
        conn.executescript(setup_sql)
        before = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        conn.close()

        repo = SharedInventoryRepo(path)
        with pytest.raises(RuntimeError, match="Wipe shared_pool.sqlite"):
            await repo._ensure_db()

        conn = sqlite3.connect(path)
        after = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        conn.close()
        assert after == before


async def test_schedulable_candidates_are_hydrated_separately_from_user_state(tmp_path):
    repo = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    try:
        pair = await repo.ensure_learning_pair(
            topic_id="topic.scheduler",
            mode=Mode.YKI,
            cefr_level="A1",
        )
        lexeme = await repo.upsert_lexeme(
            lemma="kauppa",
            lemma_type="noun_countable",
            source="test",
            **lexeme_metadata("noun_countable"),
        )
        anchor = await repo.upsert_lexeme_form(
            lexeme_id=lexeme.id,
            slot_id="nom_sg",
            surface_fi="kauppa",
            morph={"case": "nom", "number": "sg"},
            min_cefr="A1",
            catalog_content_signature="catalog-v3",
            **form_metadata("kauppa"),
        )
        additional = await repo.upsert_lexeme_form(
            lexeme_id=lexeme.id,
            slot_id="gen_sg",
            surface_fi="kaupan",
            morph={"case": "gen", "number": "sg"},
            min_cefr="A1",
            catalog_content_signature="catalog-v3",
            **form_metadata("kaupan"),
        )
        reserved = await repo.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=1,
            lexeme_id=lexeme.id,
            lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
        )
        base = _publication(anchor.id)
        await repo.publish_pair_lemma(
            pair_lemma_id=reserved.id,
            anchor_lexeme_form_id=anchor.id,
            catalog_content_signature="catalog-v3",
            projection_signature="projection-a1-yki",
            ranking_policy_version="surface-only-word-v1",
            forms=[
                base,
                PairFormPublication(
                    lexeme_form_id=additional.id,
                    stage="core",
                    stage_rank=2,
                    priority_score=0.5,
                    evidence_status="catalog_prior",
                    evidence_confidence=0.0,
                    is_anchor=False,
                    projection_signature=base.projection_signature,
                    ranking_policy_version=base.ranking_policy_version,
                    evidence_fingerprint=base.evidence_fingerprint,
                ),
            ],
            anchor_content=_content("scheduler"),
        )

        candidates = await repo.hydrate_schedulable_candidates([pair.id])

        assert [item.lexeme_form_id for item in candidates] == [anchor.id, additional.id]
        assert candidates[0].availability_state == "ready"
        assert candidates[0].content is not None
        assert candidates[1].availability_state == "planned"
        assert candidates[1].content is None
    finally:
        await repo.close()
