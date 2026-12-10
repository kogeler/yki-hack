"""Tests for settings parsing and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.conftest import write_google_service_account_key_file
from yki.config import Settings
from yki.defaults import (
    ALLOWED_LLM_PROVIDERS,
    CODEX_REASONING_EFFORTS,
    DEFAULT_CODEX_HOME_DIR,
    DEFAULT_CODEX_REASONING_EFFORT,
    DEFAULT_ANCHOR_PREFETCH_AHEAD,
    DEFAULT_DB_DIR,
    DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
    DEFAULT_GOOGLE_BATCH_GCS_BUCKET,
    DEFAULT_GOOGLE_REASONING_EFFORT,
    DEFAULT_GOOGLE_SERVICE_ACCOUNT_KEY_PATH,
    DEFAULT_KORP_FREQUENCY_STRATEGY,
    DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE,
    DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS,
    DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
    DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_OPENAI_REASONING_EFFORT,
    DEFAULT_PREFETCH_UNIT_MAX_OUTPUT_TOKENS,
    DEFAULT_SERVICE_DB_PATH,
    DEFAULT_SHARED_INVENTORY_DB_PATH,
    DEFAULT_STT_MODEL,
    DEFAULT_SUPPLY_WORKER_COUNT,
    DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS,
    DEFAULT_TTS_CACHE_DIR,
    DEFAULT_TTS_MODEL,
    DEFAULT_TEXT_MODEL,
    DEFAULT_UNTRUSTED_GENERATION_LIMIT_24H,
    GOOGLE_REASONING_EFFORTS,
    OPENAI_REASONING_EFFORTS,
    PROJECT_ROOT,
)


def test_default_llm_provider_and_model_are_codex_sol(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("YKI_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("YKI_TEXT_MODEL", raising=False)
    monkeypatch.delenv("YKI_CODEX_HOME_DIR", raising=False)

    settings = Settings(_env_file=None)

    assert DEFAULT_LLM_PROVIDER == "codex"
    assert DEFAULT_TEXT_MODEL == "gpt-5.6-sol"
    assert settings.llm_provider == DEFAULT_LLM_PROVIDER
    assert settings.text_model == DEFAULT_TEXT_MODEL
    assert settings.codex_home_dir is DEFAULT_CODEX_HOME_DIR


@pytest.mark.parametrize("field_name", ("text_model", "google_text_model"))
@pytest.mark.parametrize("value", ("", "   ", "\t\r\n"))
def test_text_model_ids_must_not_be_blank(field_name: str, value: str) -> None:
    with pytest.raises(ValidationError, match="Text model ID must not be empty"):
        Settings(**{field_name: value}, _env_file=None)


@pytest.mark.parametrize("field_name", ("text_model", "google_text_model"))
@pytest.mark.parametrize("value", (None, 123, True))
def test_text_model_ids_must_be_strings(field_name: str, value: object) -> None:
    with pytest.raises(ValidationError, match="Text model ID must be a string"):
        Settings(**{field_name: value}, _env_file=None)


def test_text_model_ids_are_trimmed() -> None:
    settings = Settings(
        text_model="  gpt-test  ",
        google_text_model="  google/gemini-test  ",
        _env_file=None,
    )

    assert settings.text_model == "gpt-test"
    assert settings.google_text_model == "google/gemini-test"


def test_allowed_users_accept_ids_and_normalize_usernames() -> None:
    settings = Settings(
        allowed_user_ids=[123456789, " @Mixed_User ", "@mixed_user"],
        _env_file=None,
    )

    assert settings.allowed_user_ids == [123456789, "@mixed_user"]


def test_allowed_users_load_mixed_json_list_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "YKI_ALLOWED_USER_IDS",
        '[123456789,"@Mixed_User"]',
    )

    settings = Settings(_env_file=None)

    assert settings.allowed_user_ids == [123456789, "@mixed_user"]


def test_untrusted_users_are_independent_and_normalized() -> None:
    settings = Settings(
        allowed_user_ids=[111],
        untrusted_user_ids=[222, " @Guest_User ", "@guest_user"],
        _env_file=None,
    )

    assert settings.allowed_user_ids == [111]
    assert settings.untrusted_user_ids == [222, "@guest_user"]


def test_untrusted_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YKI_UNTRUSTED_USER_IDS", '[222,"@Guest_User"]')
    monkeypatch.setenv("YKI_UNTRUSTED_GENERATION_LIMIT_24H", "7")

    settings = Settings(_env_file=None)

    assert settings.untrusted_user_ids == [222, "@guest_user"]
    assert settings.untrusted_generation_limit_24h == 7


def test_untrusted_generation_limit_defaults_to_five() -> None:
    settings = Settings(_env_file=None)

    assert DEFAULT_UNTRUSTED_GENERATION_LIMIT_24H == 5
    assert settings.untrusted_generation_limit_24h == 5


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "1.5", "invalid"])
def test_untrusted_generation_limit_must_be_a_positive_integer(value: object) -> None:
    with pytest.raises(ValidationError, match="Untrusted generation limit"):
        Settings(untrusted_generation_limit_24h=value, _env_file=None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "selector",
    [0, -1, True, "username", "@bad!", "@tiny"],
)
def test_allowed_users_reject_invalid_selectors(selector: object) -> None:
    with pytest.raises(ValidationError, match="Telegram|Allowed users"):
        Settings(allowed_user_ids=[selector], _env_file=None)


def test_codex_runtime_paths_resolve_from_project_root():
    settings = Settings(
        codex_home_dir=Path("data/test-codex-home"),
        _env_file=None,
    )

    assert settings.codex_home_dir == (PROJECT_ROOT / "data/test-codex-home").resolve()


def test_default_openai_audio_models_are_current(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("YKI_STT_MODEL", raising=False)
    monkeypatch.delenv("YKI_TTS_MODEL", raising=False)

    settings = Settings(_env_file=None)

    assert DEFAULT_STT_MODEL == "gpt-transcribe"
    assert DEFAULT_TTS_MODEL == "gpt-4o-mini-tts"
    assert settings.stt_model == DEFAULT_STT_MODEL
    assert settings.tts_model == DEFAULT_TTS_MODEL


def test_log_levels_accept_known_values(tmp_path: Path):
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        db_dir=tmp_path / "dbs",
        log_level="WARNING",
        app_log_level="DEBUG",
        _env_file=None,
    )
    assert settings.log_level == "WARNING"
    assert settings.app_log_level == "DEBUG"


def test_log_levels_reject_unknown_value(tmp_path: Path):
    with pytest.raises(ValidationError):
        Settings(
            telegram_token="token",
            openai_api_key="key",
            allowed_user_ids=[1],
            db_dir=tmp_path / "dbs",
            app_log_level="VERBOSE",  # type: ignore[arg-type]
            _env_file=None,
        )


def test_db_dir_defaults_to_project_folder(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("YKI_DB_DIR", raising=False)
    monkeypatch.delenv("YKI_LOCAL_DB_DIR", raising=False)
    monkeypatch.delenv("YKI_TTS_CACHE_DIR", raising=False)
    monkeypatch.delenv("YKI_SERVICE_DB_PATH", raising=False)
    monkeypatch.delenv("YKI_SHARED_INVENTORY_DB_PATH", raising=False)

    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        _env_file=None,
    )

    assert settings.db_dir == DEFAULT_DB_DIR.resolve()
    assert settings.tts_cache_dir == DEFAULT_TTS_CACHE_DIR.resolve()
    assert settings.service_db_path == DEFAULT_SERVICE_DB_PATH.resolve()
    assert settings.shared_inventory_db_path == DEFAULT_SHARED_INVENTORY_DB_PATH.resolve()


def test_local_db_dir_overrides_db_dir(tmp_path: Path):
    override_dir = tmp_path / "local-dbs"

    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        db_dir=tmp_path / "legacy-dbs",
        local_db_dir=override_dir,
        _env_file=None,
    )

    assert settings.db_dir == override_dir.resolve()
    assert settings.local_db_dir == override_dir.resolve()


def test_relative_local_db_dir_resolves_from_project_root():
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        local_db_dir=Path("tmp/local-dbs"),
        _env_file=None,
    )

    assert settings.db_dir == (PROJECT_ROOT / "tmp/local-dbs").resolve()


def test_relative_tts_cache_dir_resolves_from_project_root():
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        tts_cache_dir=Path("tmp/tts-cache"),
        _env_file=None,
    )

    assert settings.tts_cache_dir == (PROJECT_ROOT / "tmp/tts-cache").resolve()


def test_relative_service_db_path_resolves_from_project_root():
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        service_db_path=Path("tmp/service.sqlite"),
        _env_file=None,
    )

    assert settings.service_db_path == (PROJECT_ROOT / "tmp/service.sqlite").resolve()


def test_relative_shared_inventory_db_path_resolves_from_project_root():
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        shared_inventory_db_path=Path("tmp/shared_inventory.sqlite"),
        _env_file=None,
    )

    assert (
        settings.shared_inventory_db_path
        == (PROJECT_ROOT / "tmp/shared_inventory.sqlite").resolve()
    )


def test_google_service_account_default_resolves_from_project_root():
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        _env_file=None,
    )

    assert DEFAULT_GOOGLE_SERVICE_ACCOUNT_KEY_PATH is not None
    assert (
        settings.google_service_account_key_path
        == (PROJECT_ROOT / DEFAULT_GOOGLE_SERVICE_ACCOUNT_KEY_PATH).resolve()
    )


def test_provider_reasoning_and_split_token_limits_have_expected_defaults(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("YKI_CODEX_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("YKI_OPENAI_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("YKI_GOOGLE_REASONING_EFFORT", raising=False)
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        allowed_user_ids=[1],
        _env_file=None,
    )
    assert settings.codex_reasoning_effort == DEFAULT_CODEX_REASONING_EFFORT
    assert settings.openai_reasoning_effort == DEFAULT_OPENAI_REASONING_EFFORT
    assert settings.google_reasoning_effort == DEFAULT_GOOGLE_REASONING_EFFORT
    assert settings.reasoning_effort == DEFAULT_CODEX_REASONING_EFFORT
    assert settings.topic_seeds_reasoning_effort == DEFAULT_CODEX_REASONING_EFFORT
    assert settings.feedback_max_output_tokens == DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS
    assert settings.topic_seeds_max_output_tokens == DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS
    assert settings.lemma_type_max_output_tokens == DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS
    assert settings.lemma_forms_max_output_tokens == DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS
    assert settings.prefetch_unit_max_output_tokens == DEFAULT_PREFETCH_UNIT_MAX_OUTPUT_TOKENS
    assert (
        settings.llm_max_output_tokens_retry_ceiling == DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING
    )
    assert settings.korp_frequency_strategy == DEFAULT_KORP_FREQUENCY_STRATEGY
    assert settings.google_batch_gcs_bucket == DEFAULT_GOOGLE_BATCH_GCS_BUCKET
    assert settings.initial_anchor_bootstrap_size == DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE
    assert settings.anchor_prefetch_ahead == DEFAULT_ANCHOR_PREFETCH_AHEAD
    assert settings.supply_worker_count == DEFAULT_SUPPLY_WORKER_COUNT


@pytest.mark.parametrize(
    ("field_name", "value"),
    (
        ("initial_anchor_bootstrap_size", 0),
        ("anchor_prefetch_ahead", -1),
        ("supply_worker_count", 0),
        ("supply_worker_count", 33),
    ),
)
def test_supply_settings_reject_invalid_bounds(field_name: str, value: int):
    with pytest.raises(ValidationError):
        Settings(**{field_name: value}, _env_file=None)


def test_supply_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("YKI_INITIAL_ANCHOR_BOOTSTRAP_SIZE", "8")
    monkeypatch.setenv("YKI_ANCHOR_PREFETCH_AHEAD", "4")
    monkeypatch.setenv("YKI_SUPPLY_WORKER_COUNT", "3")

    settings = Settings(_env_file=None)

    assert settings.initial_anchor_bootstrap_size == 8
    assert settings.anchor_prefetch_ahead == 4
    assert settings.supply_worker_count == 3


def test_token_limits_reject_too_small_values():
    with pytest.raises(ValidationError):
        Settings(
            telegram_token="token",
            openai_api_key="key",
            allowed_user_ids=[1],
            llm_max_output_tokens_retry_ceiling=32,
            _env_file=None,
        )


@pytest.mark.parametrize(
    ("provider", "field_name", "value", "allowed"),
    (
        ("codex", "codex_reasoning_effort", "minimal", CODEX_REASONING_EFFORTS),
        ("openai", "openai_reasoning_effort", "max", OPENAI_REASONING_EFFORTS),
        ("google", "google_reasoning_effort", "high", GOOGLE_REASONING_EFFORTS),
    ),
)
def test_provider_reasoning_effort_accepts_its_documented_values(
    provider: str,
    field_name: str,
    value: str,
    allowed: tuple[str, ...],
):
    settings = Settings(
        llm_provider=provider,
        **{field_name: value.upper()},
        _env_file=None,
    )

    assert value in allowed
    assert getattr(settings, field_name) == value
    assert settings.reasoning_effort == value
    assert settings.topic_seeds_reasoning_effort == value


@pytest.mark.parametrize(
    ("field_name", "value"),
    (
        ("codex_reasoning_effort", "max"),
        ("openai_reasoning_effort", "minimal"),
        ("google_reasoning_effort", "xhigh"),
    ),
)
def test_provider_reasoning_effort_rejects_value_from_another_provider(
    field_name: str,
    value: str,
):
    with pytest.raises(ValidationError):
        Settings(
            telegram_token="token",
            openai_api_key="key",
            allowed_user_ids=[1],
            **{field_name: value},
            _env_file=None,
        )


def test_korp_frequency_strategy_rejects_unknown_value():
    with pytest.raises(ValidationError):
        Settings(
            telegram_token="token",
            openai_api_key="key",
            allowed_user_ids=[1],
            korp_frequency_strategy="count_only",  # type: ignore[arg-type]
            _env_file=None,
        )


def test_google_batch_allows_empty_bucket_for_auto_derivation(tmp_path: Path):
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        google_service_account_key_path=write_google_service_account_key_file(tmp_path),
        allowed_user_ids=[1],
        llm_provider="google",
        google_batch_gcs_bucket="",
        _env_file=None,
    )

    assert settings.google_batch_gcs_bucket == ""


@pytest.mark.parametrize("provider", ALLOWED_LLM_PROVIDERS)
def test_llm_provider_accepts_known_values(provider: str, tmp_path: Path):
    settings = Settings(
        telegram_token="token",
        openai_api_key="key",
        google_service_account_key_path=write_google_service_account_key_file(tmp_path),
        allowed_user_ids=[1],
        llm_provider=provider,
        _env_file=None,
    )
    assert settings.llm_provider == provider


def test_llm_provider_rejects_unknown_value():
    with pytest.raises(ValidationError):
        Settings(
            telegram_token="token",
            openai_api_key="key",
            allowed_user_ids=[1],
            llm_provider="anthropic",  # type: ignore[arg-type]
            _env_file=None,
        )
