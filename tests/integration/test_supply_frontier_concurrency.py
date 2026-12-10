"""Integration tests for concurrent HWM and contiguous shared frontiers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from yki.core.models import InventoryCardContent, Mode
from yki.core.prefetch.frontier import plan_anchor_supply
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication
from tests.learning_support import make_card_content
from tests.shared_inventory_support import (
    form_metadata,
    lemma_type_resolution_json,
    lexeme_metadata,
)

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


def _content(rank: int) -> InventoryCardContent:
    return make_card_content(
        phrase_fi=f"Sana {rank}",
        phrase_ru=f"Слово {rank}",
        dialogue_fi=f"— Sana {rank}\n— Hyvä",
        dialogue_ru=f"— Слово {rank}\n— Хорошо",
        exercise_prompt=f"Sano {rank}",
        correct_answer=f"Sana {rank}",
    )


async def _publish_rank(repo: SharedInventoryRepo, pair_id: int, rank: int):
    lexeme = await repo.upsert_lexeme(
        lemma=f"sana{rank}",
        lemma_type="invariant",
        source="test",
        **lexeme_metadata("invariant"),
    )
    form = await repo.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="base",
        surface_fi=f"sana{rank}",
        morph={"form": "base"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata(f"sana{rank}"),
    )
    reserved = await repo.reserve_pair_rank(
        pair_id=pair_id,
        learning_rank=rank,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    published = await repo.publish_pair_lemma(
        pair_lemma_id=reserved.id,
        anchor_lexeme_form_id=form.id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        forms=(
            PairFormPublication(
                lexeme_form_id=form.id,
                stage="core",
                stage_rank=1,
                priority_score=1.0,
                evidence_status="catalog_prior",
                evidence_confidence=0.0,
                is_anchor=True,
                projection_signature="projection-a1-yki",
                ranking_policy_version="form-rank-v1",
                evidence_fingerprint="none",
            ),
        ),
        anchor_content=_content(rank),
    )
    return published


async def test_concurrent_hwm_max_and_out_of_order_frontier(tmp_path):
    path = tmp_path / "shared.sqlite"
    first = SharedInventoryRepo(path)
    second = SharedInventoryRepo(path)
    try:
        pair = await first.ensure_learning_pair(
            topic_id="topic.frontier",
            mode=Mode.YKI,
            cefr_level="A1",
        )
        results = await asyncio.gather(
            first.advance_requested_high_watermark(pair.id, 4),
            second.advance_requested_high_watermark(pair.id, 11),
            first.advance_requested_high_watermark(pair.id, 7),
        )
        assert max(results) == 11
        assert (await first.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 11

        await _publish_rank(first, pair.id, 3)
        assert await second.recompute_ready_anchor_frontier(pair.id) == 0
        await _publish_rank(second, pair.id, 1)
        assert await first.recompute_ready_anchor_frontier(pair.id) == 1
        await _publish_rank(first, pair.id, 2)
        assert await second.recompute_ready_anchor_frontier(pair.id) == 3
    finally:
        await first.close()
        await second.close()


async def test_poison_candidate_replacement_preserves_rank_identity(tmp_path):
    repo = SharedInventoryRepo(tmp_path / "shared.sqlite")
    try:
        pair = await repo.ensure_learning_pair(
            topic_id="topic.poison",
            mode=Mode.YKI,
            cefr_level="A1",
        )
        first_lexeme = await repo.upsert_lexeme(
            lemma="huono",
            lemma_type="invariant",
            source="test",
            **lexeme_metadata("invariant"),
        )
        reserved = await repo.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=1,
            lexeme_id=first_lexeme.id,
            lemma_type_resolution_json=lemma_type_resolution_json(first_lexeme),
        )
        for attempt in range(3):
            failed = await repo.record_reserved_pair_failure(
                reserved.id,
                failure_code=f"quality-{attempt}",
            )
        ranks = await repo.list_pair_anchor_ranks(pair.id, through_rank=6)
        plan = plan_anchor_supply(
            supply_state=await repo.get_pair_supply_state(pair.id),
            ranks=ranks,
            now=NOW,
        )
        assert failed.failure_count == 3
        assert (plan.action, plan.learning_rank) == ("replace", 1)

        replacement_lexeme = await repo.upsert_lexeme(
            lemma="parempi",
            lemma_type="invariant",
            source="test",
            **lexeme_metadata("invariant"),
        )
        replacement = await repo.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=1,
            lexeme_id=replacement_lexeme.id,
            lemma_type_resolution_json=lemma_type_resolution_json(replacement_lexeme),
        )
        assert replacement.id == reserved.id
        replaced_rank = (await repo.list_pair_anchor_ranks(pair.id, through_rank=1))[0]
        assert replaced_rank.lexeme_id == replacement_lexeme.id
        assert replaced_rank.failure_count == 0
        assert replaced_rank.reservation_attempts == 2
    finally:
        await repo.close()
