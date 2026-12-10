"""Tests for the canonical wipe-only service V10 bootstrap."""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from yki.db.service_migrations import SERVICE_SCHEMA_VERSION, apply_service_migrations


@pytest.fixture
async def fresh_db(tmp_path):
    db = await aiosqlite.connect(tmp_path / "service.sqlite")
    db.row_factory = aiosqlite.Row
    yield db
    await db.close()


async def _table_names(db: aiosqlite.Connection) -> set[str]:
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ) as cursor:
        return {str(row[0]) for row in await cursor.fetchall()}


async def _columns(db: aiosqlite.Connection, table: str) -> set[str]:
    async with db.execute(f"PRAGMA table_info({table})") as cursor:
        return {str(row[1]) for row in await cursor.fetchall()}


async def _version(db: aiosqlite.Connection) -> int:
    async with db.execute("SELECT version FROM schema_version") as cursor:
        row = await cursor.fetchone()
    return int(row[0])


@pytest.mark.asyncio
async def test_fresh_db_creates_exact_v10_tables(fresh_db):
    await apply_service_migrations(fresh_db)
    assert await _table_names(fresh_db) == {
        "schema_version",
        "prefetch_runs",
        "form_supply_demands",
        "form_supply_demand_sources",
        "supply_dispatch_state",
        "supply_pair_lane_state",
        "supply_prerequisite_work",
        "supply_card_work",
        "prefetch_batch_jobs",
        "prefetch_stage_calls",
        "prefetch_flow_events",
        "llm_provider_thread_attempts",
    }
    assert await _version(fresh_db) == SERVICE_SCHEMA_VERSION == 10


@pytest.mark.asyncio
async def test_v10_uses_stable_ids_and_has_no_raw_supply_payload_columns(fresh_db):
    await apply_service_migrations(fresh_db)
    card_columns = await _columns(fresh_db, "supply_card_work")
    assert {
        "pair_id",
        "pair_lemma_id",
        "lexeme_id",
        "lexeme_form_id",
        "learning_item_id",
        "content_policy_version",
        "projection_signature",
        "attempt_no",
        "custom_id",
        "request_fingerprint",
    } <= card_columns
    forbidden = {
        "topic_id",
        "mode",
        "lemma",
        "required_target_form",
        "generated_phrase_fi",
        "generated_target_form",
        "raw_content",
        "request_payload",
        "response_payload",
        "prompt",
    }
    for table in await _table_names(fresh_db) - {"llm_provider_thread_attempts"}:
        assert not (await _columns(fresh_db, table) & forbidden), table
    assert {
        "provider",
        "scope_kind",
        "user_id",
        "topic_id",
        "cefr_level",
        "mode",
        "provider_attempt_id",
        "task_id",
        "task_role",
        "prompt_fingerprint",
        "model",
        "thread_id",
        "lifecycle_state",
        "outcome",
        "cleanup_error",
        "archived_at",
    } <= await _columns(fresh_db, "llm_provider_thread_attempts")


@pytest.mark.asyncio
async def test_demand_dispatch_and_work_constraints_exist(fresh_db):
    await apply_service_migrations(fresh_db)
    assert "work_key" in await _columns(fresh_db, "prefetch_runs")
    demand_columns = await _columns(fresh_db, "form_supply_demands")
    assert {
        "pair_id",
        "learning_item_id",
        "desired",
        "status",
        "urgency",
        "not_before",
        "state_version",
    } <= demand_columns
    source_columns = await _columns(fresh_db, "form_supply_demand_sources")
    assert {
        "requester_key",
        "request_generation",
        "source_key",
        "lease_expires_at",
        "last_reconciled_at",
        "absent_reconciliation_id",
        "withdrawal_eligible_at",
    } <= source_columns

    async with fresh_db.execute("SELECT * FROM supply_dispatch_state") as cursor:
        singleton = await cursor.fetchone()
    assert dict(singleton) == {
        "singleton_id": 1,
        "cycle_sequence": 0,
        "lane_cursor": 0,
        "state_version": 0,
        "updated_at": singleton["updated_at"],
    }


@pytest.mark.asyncio
async def test_stage_and_event_rows_keep_structured_checkpoint_trace_link_only(fresh_db):
    await apply_service_migrations(fresh_db)
    stage_columns = await _columns(fresh_db, "prefetch_stage_calls")
    assert {
        "requested_transport",
        "actual_transport",
        "checkpoint_json",
        "request_keys_json",
        "trace_id",
        "prerequisite_work_id",
        "card_work_id",
        "finished_at",
        "prompt_task_id",
        "prompt_version",
        "prompt_fingerprint",
        "schema_hash",
    } <= stage_columns
    assert (
        not {
            "transport",
            "stage_input_json",
            "stage_output_json",
            "raw_content",
            "vertex_job_name",
            "vertex_custom_ids",
        }
        & stage_columns
    )
    assert {
        "trace_id",
        "issues_json",
        "extra_json",
        "stage_call_id",
        "card_work_id",
    } <= await _columns(fresh_db, "prefetch_flow_events")


@pytest.mark.asyncio
async def test_foreign_keys_and_integrity_are_clean(fresh_db):
    await apply_service_migrations(fresh_db)
    async with fresh_db.execute("PRAGMA foreign_keys") as cursor:
        assert int((await cursor.fetchone())[0]) == 1
    async with fresh_db.execute("PRAGMA foreign_key_check") as cursor:
        assert await cursor.fetchall() == []
    async with fresh_db.execute("PRAGMA integrity_check") as cursor:
        assert (await cursor.fetchone())[0] == "ok"


@pytest.mark.asyncio
async def test_idempotent_apply(fresh_db):
    await apply_service_migrations(fresh_db)
    await apply_service_migrations(fresh_db)
    assert await _version(fresh_db) == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [1, 6, 7, 8, 9])
async def test_old_versions_require_wipe(fresh_db, version):
    await fresh_db.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
    await fresh_db.execute("INSERT INTO schema_version VALUES (?)", (version,))
    await fresh_db.commit()
    with pytest.raises(RuntimeError, match="Incompatible service schema version"):
        await apply_service_migrations(fresh_db)


@pytest.mark.asyncio
async def test_future_version_requires_wipe(fresh_db):
    await fresh_db.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
    await fresh_db.execute("INSERT INTO schema_version VALUES (999)")
    await fresh_db.commit()
    with pytest.raises(RuntimeError, match="Incompatible"):
        await apply_service_migrations(fresh_db)


@pytest.mark.asyncio
async def test_unversioned_existing_tables_require_wipe(fresh_db):
    await fresh_db.execute("CREATE TABLE prefetched_units (id INTEGER PRIMARY KEY)")
    await fresh_db.commit()
    with pytest.raises(RuntimeError, match="Incompatible unversioned"):
        await apply_service_migrations(fresh_db)


@pytest.mark.asyncio
async def test_concurrent_first_bootstrap_is_atomic(tmp_path):
    path = tmp_path / "service.sqlite"
    first = await aiosqlite.connect(path, timeout=30)
    second = await aiosqlite.connect(path, timeout=30)
    try:
        await first.execute("PRAGMA busy_timeout=30000")
        await second.execute("PRAGMA busy_timeout=30000")
        await asyncio.gather(
            apply_service_migrations(first),
            apply_service_migrations(second),
        )
        assert await _version(first) == await _version(second) == 10
        assert await _table_names(first) == await _table_names(second)
    finally:
        await first.close()
        await second.close()
