"""Small guards for intentionally removed runtime modules and symbols."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_legacy_producer_cluster_stays_deleted() -> None:
    package = ROOT / "src" / "yki" / "core" / "prefetch"
    deleted = (
        "batch_executor.py",
        "batch_results.py",
        "checkpoints.py",
        "sequential_executor.py",
        "targets.py",
        "topic_seeds.py",
        "topup.py",
        "units.py",
        "work_state.py",
    )
    assert all(not (package / name).exists() for name in deleted)


def test_bot_dead_code_symbols_stay_removed() -> None:
    conversation = (ROOT / "src/yki/bot/conversation.py").read_text(encoding="utf-8")
    models = (ROOT / "src/yki/core/models.py").read_text(encoding="utf-8")
    assert "UNIT_DISPLAY" not in conversation
    assert "class LearningUnit:" not in models
    assert not (ROOT / "src/yki/adapters/telegram.py").exists()


def test_package_has_no_imports_of_deleted_modules() -> None:
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted((ROOT / "src/yki").rglob("*.py"))
    )
    assert "yki.core.form_selection" not in source
    assert "yki.core.prefetch_work" not in source
    assert "yki.db.shared_pool_repo" not in source
    assert not (ROOT / "src/yki/core/prefetch_observability.py").exists()
