"""Architecture guards for the stable inventory/supply cutover."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "yki"


def _production_text() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(SRC.rglob("*.py")))


def test_removed_cursor_and_buffer_vocabulary_cannot_return_to_production() -> None:
    banned = (
        "is_" + "presented",
        "topic_card_" + "pointer",
        "get_next_card_" + "after",
        "count_unpresented_" + "cards",
        "mark_card_" + "presented",
        "topic_generation_" + "progress",
        "next_required_form_" + "focus",
        "PREFETCH_BUFFER_" + "SIZE",
        "prefetch_buffer_" + "size",
    )
    source = _production_text()
    assert all(symbol not in source for symbol in banned)


def test_old_shared_card_and_prefetch_facades_are_absent() -> None:
    source = _production_text()
    assert "Shared" + "PoolRepo" not in source
    assert "Prefetch" + "BufferService" not in source
    assert not (SRC / "db" / "shared_pool_repo.py").exists()
    assert not (SRC / "core" / "prefetch_work.py").exists()


def test_public_prefetch_facade_exports_only_stable_symbols() -> None:
    tree = ast.parse((SRC / "core" / "prefetch" / "__init__.py").read_text(encoding="utf-8"))
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
    )
    assert ast.literal_eval(assignment.value) == ["SharedSupplyService", "SupplyTarget"]


def test_supply_finalization_checks_target_before_candidate_persistence() -> None:
    path = SRC / "core" / "prefetch" / "supply_executor.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "execute_finalize"
    )
    calls = [
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    assert calls.index("_validate_card_work_identity") < calls.index("save_candidate_card_version")
    assert calls.index("save_candidate_card_version") < calls.index(
        "activate_candidate_card_version"
    )


def test_service_schema_does_not_store_raw_provider_payloads() -> None:
    schema = (SRC / "db" / "service_migrations.py").read_text(encoding="utf-8")
    assert "system_prompt" not in schema
    assert "user_prompt" not in schema
    assert "provider_payload" not in schema
    assert "response_payload" not in schema
