"""Application settings loaded from environment variables."""

import re
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings

from yki.defaults import (
    ALLOWED_LLM_PROVIDERS,
    AllowedUserSelector,
    CODEX_REASONING_EFFORTS,
    DEFAULT_ALLOWED_USER_IDS,
    DEFAULT_APP_LOG_LEVEL,
    DEFAULT_ANCHOR_PREFETCH_AHEAD,
    DEFAULT_CODEX_HOME_DIR,
    DEFAULT_CODEX_REASONING_EFFORT,
    DEFAULT_DB_DIR,
    DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
    DEFAULT_GOOGLE_BATCH_GCS_BUCKET,
    DEFAULT_GOOGLE_BATCH_POLL_INTERVAL_SEC,
    DEFAULT_GOOGLE_REASONING_EFFORT,
    DEFAULT_GOOGLE_SERVICE_ACCOUNT_KEY_PATH,
    DEFAULT_GOOGLE_TEXT_MODEL,
    DEFAULT_GOOGLE_VERTEX_LOCATION,
    DEFAULT_KORP_BASE_URL,
    DEFAULT_KORP_FREQUENCY_STRATEGY,
    DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS,
    DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
    DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_LLM_TRACE_DB_PATH,
    DEFAULT_LLM_TRACE_DIR,
    DEFAULT_LOCAL_DB_DIR,
    DEFAULT_LOG_LEVEL,
    DEFAULT_OPENAI_API_KEY,
    DEFAULT_OPENAI_REASONING_EFFORT,
    DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE,
    DEFAULT_PREFETCH_UNIT_MAX_OUTPUT_TOKENS,
    DEFAULT_SERVICE_DB_PATH,
    DEFAULT_SHARED_INVENTORY_DB_PATH,
    DEFAULT_STT_MODEL,
    DEFAULT_SUPPLY_WORKER_COUNT,
    DEFAULT_TELEGRAM_TOKEN,
    DEFAULT_TEXT_MODEL,
    DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS,
    DEFAULT_TTS_CACHE_DIR,
    DEFAULT_TTS_MODEL,
    DEFAULT_UNTRUSTED_GENERATION_LIMIT_24H,
    DEFAULT_UNTRUSTED_USER_IDS,
    KORP_FREQUENCY_STRATEGIES,
    GOOGLE_REASONING_EFFORTS,
    OPENAI_REASONING_EFFORTS,
    PROJECT_ROOT,
)

ALLOWED_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
ALLOWED_CODEX_REASONING_EFFORTS = set(CODEX_REASONING_EFFORTS)
ALLOWED_OPENAI_REASONING_EFFORTS = set(OPENAI_REASONING_EFFORTS)
ALLOWED_GOOGLE_REASONING_EFFORTS = set(GOOGLE_REASONING_EFFORTS)
ALLOWED_KORP_FREQUENCY_STRATEGIES = set(KORP_FREQUENCY_STRATEGIES)
ALLOWED_LLM_PROVIDERS_SET = set(ALLOWED_LLM_PROVIDERS)
TELEGRAM_USERNAME_RE = re.compile(r"^@[A-Za-z0-9_]{5,32}$")


class Settings(BaseSettings):
    model_config = {
        "env_prefix": "YKI_",
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }

    # Telegram
    telegram_token: str = DEFAULT_TELEGRAM_TOKEN
    allowed_user_ids: list[AllowedUserSelector] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_USER_IDS)
    )
    untrusted_user_ids: list[AllowedUserSelector] = Field(
        default_factory=lambda: list(DEFAULT_UNTRUSTED_USER_IDS)
    )
    untrusted_generation_limit_24h: int = DEFAULT_UNTRUSTED_GENERATION_LIMIT_24H

    # LLM provider
    llm_provider: str = DEFAULT_LLM_PROVIDER

    # OpenAI
    openai_api_key: str = DEFAULT_OPENAI_API_KEY
    text_model: str = DEFAULT_TEXT_MODEL
    stt_model: str = DEFAULT_STT_MODEL
    tts_model: str = DEFAULT_TTS_MODEL
    codex_home_dir: Path | None = DEFAULT_CODEX_HOME_DIR
    codex_reasoning_effort: str = DEFAULT_CODEX_REASONING_EFFORT
    openai_reasoning_effort: str = DEFAULT_OPENAI_REASONING_EFFORT
    google_reasoning_effort: str = DEFAULT_GOOGLE_REASONING_EFFORT
    feedback_max_output_tokens: int = DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS
    topic_seeds_max_output_tokens: int = DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS
    lemma_type_max_output_tokens: int = DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS
    lemma_forms_max_output_tokens: int = DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS
    prefetch_unit_max_output_tokens: int = DEFAULT_PREFETCH_UNIT_MAX_OUTPUT_TOKENS
    llm_max_output_tokens_retry_ceiling: int = DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING

    # Google Vertex AI
    google_service_account_key_path: Path | None = DEFAULT_GOOGLE_SERVICE_ACCOUNT_KEY_PATH
    google_vertex_location: str = DEFAULT_GOOGLE_VERTEX_LOCATION
    google_text_model: str = DEFAULT_GOOGLE_TEXT_MODEL

    # Google Batch API
    google_batch_poll_interval_sec: float = DEFAULT_GOOGLE_BATCH_POLL_INTERVAL_SEC
    google_batch_gcs_bucket: str = DEFAULT_GOOGLE_BATCH_GCS_BUCKET

    # Shared supply
    initial_anchor_bootstrap_size: int = DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE
    anchor_prefetch_ahead: int = DEFAULT_ANCHOR_PREFETCH_AHEAD
    supply_worker_count: int = DEFAULT_SUPPLY_WORKER_COUNT

    # Storage
    db_dir: Path = DEFAULT_DB_DIR
    local_db_dir: Path | None = DEFAULT_LOCAL_DB_DIR
    tts_cache_dir: Path = DEFAULT_TTS_CACHE_DIR
    service_db_path: Path = DEFAULT_SERVICE_DB_PATH
    shared_inventory_db_path: Path = DEFAULT_SHARED_INVENTORY_DB_PATH
    llm_trace_db_path: Path = DEFAULT_LLM_TRACE_DB_PATH
    llm_trace_dir: Path = DEFAULT_LLM_TRACE_DIR

    # Korp API
    korp_base_url: str = DEFAULT_KORP_BASE_URL
    korp_frequency_strategy: str = DEFAULT_KORP_FREQUENCY_STRATEGY

    # Logging
    log_level: str = DEFAULT_LOG_LEVEL
    app_log_level: str = DEFAULT_APP_LOG_LEVEL

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _validate_llm_provider(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in ALLOWED_LLM_PROVIDERS_SET:
            raise ValueError(
                f"Unsupported LLM provider '{value}'. Allowed: {sorted(ALLOWED_LLM_PROVIDERS_SET)}"
            )
        return normalized

    @field_validator("text_model", "google_text_model", mode="before")
    @classmethod
    def _validate_text_model_id(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Text model ID must be a string")
        normalized = value.strip()
        if not normalized:
            raise ValueError("Text model ID must not be empty")
        return normalized

    @field_validator("allowed_user_ids", "untrusted_user_ids", mode="before")
    @classmethod
    def _validate_allowed_user_selectors(cls, value: object) -> list[AllowedUserSelector]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("Allowed users must be a list")
        normalized: list[AllowedUserSelector] = []
        seen: set[AllowedUserSelector] = set()
        for selector in value:
            item: AllowedUserSelector
            if type(selector) is int:
                if selector <= 0:
                    raise ValueError("Telegram user IDs must be positive integers")
                item = selector
            elif isinstance(selector, str):
                item = selector.strip().casefold()
                if TELEGRAM_USERNAME_RE.fullmatch(item) is None:
                    raise ValueError(
                        "Telegram usernames must start with @ and contain 5-32 "
                        "ASCII letters, digits, or underscores"
                    )
            else:
                raise ValueError(
                    "Allowed users must contain positive integer IDs or @username strings"
                )
            if item not in seen:
                normalized.append(item)
                seen.add(item)
        return normalized

    @field_validator("untrusted_generation_limit_24h", mode="before")
    @classmethod
    def _validate_untrusted_generation_limit(cls, value: object) -> int:
        if type(value) is int:
            limit = value
        elif isinstance(value, str) and value.strip().isdigit():
            limit = int(value.strip())
        else:
            raise ValueError("Untrusted generation limit must be a positive integer")
        if limit < 1:
            raise ValueError("Untrusted generation limit must be >= 1")
        return limit

    @field_validator("log_level", "app_log_level", mode="before")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        normalized = str(value).strip().upper()
        if normalized not in ALLOWED_LOG_LEVELS:
            raise ValueError(
                f"Unsupported log level '{value}'. Allowed: {sorted(ALLOWED_LOG_LEVELS)}"
            )
        return normalized

    @field_validator("codex_reasoning_effort", mode="before")
    @classmethod
    def _validate_codex_reasoning_effort(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in ALLOWED_CODEX_REASONING_EFFORTS:
            raise ValueError(
                "Unsupported Codex reasoning effort "
                f"'{value}'. Allowed: {sorted(ALLOWED_CODEX_REASONING_EFFORTS)}"
            )
        return normalized

    @field_validator("openai_reasoning_effort", mode="before")
    @classmethod
    def _validate_openai_reasoning_effort(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in ALLOWED_OPENAI_REASONING_EFFORTS:
            raise ValueError(
                "Unsupported OpenAI reasoning effort "
                f"'{value}'. Allowed: {sorted(ALLOWED_OPENAI_REASONING_EFFORTS)}"
            )
        return normalized

    @field_validator("google_reasoning_effort", mode="before")
    @classmethod
    def _validate_google_reasoning_effort(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in ALLOWED_GOOGLE_REASONING_EFFORTS:
            raise ValueError(
                "Unsupported Google reasoning effort "
                f"'{value}'. Allowed: {sorted(ALLOWED_GOOGLE_REASONING_EFFORTS)}"
            )
        return normalized

    @field_validator("korp_frequency_strategy", mode="before")
    @classmethod
    def _validate_korp_frequency_strategy(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in ALLOWED_KORP_FREQUENCY_STRATEGIES:
            raise ValueError(
                "Unsupported Korp frequency strategy "
                f"'{value}'. Allowed: {sorted(ALLOWED_KORP_FREQUENCY_STRATEGIES)}"
            )
        return normalized

    @field_validator("google_vertex_location", mode="before")
    @classmethod
    def _validate_google_vertex_location(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if not normalized:
            raise ValueError("Google Vertex location must not be empty")
        return normalized

    @field_validator(
        "google_batch_poll_interval_sec",
        mode="before",
    )
    @classmethod
    def _validate_positive_batch_seconds(cls, value: float) -> float:
        seconds = float(value)
        if seconds <= 0:
            raise ValueError("Batch timing value must be > 0")
        return seconds

    @field_validator("initial_anchor_bootstrap_size", mode="before")
    @classmethod
    def _validate_initial_anchor_bootstrap_size(cls, value: int) -> int:
        count = int(value)
        if count < 1:
            raise ValueError("Initial anchor bootstrap size must be >= 1")
        return count

    @field_validator("anchor_prefetch_ahead", mode="before")
    @classmethod
    def _validate_anchor_prefetch_ahead(cls, value: int) -> int:
        count = int(value)
        if count < 0:
            raise ValueError("Anchor prefetch ahead must be >= 0")
        return count

    @field_validator("supply_worker_count", mode="before")
    @classmethod
    def _validate_supply_worker_count(cls, value: int) -> int:
        count = int(value)
        if not 1 <= count <= 32:
            raise ValueError("Supply worker count must be between 1 and 32")
        return count

    @field_validator("google_batch_gcs_bucket", mode="before")
    @classmethod
    def _validate_google_batch_gcs_bucket(cls, value: str) -> str:
        return str(value).strip()

    @field_validator(
        "feedback_max_output_tokens",
        "topic_seeds_max_output_tokens",
        "lemma_type_max_output_tokens",
        "lemma_forms_max_output_tokens",
        "prefetch_unit_max_output_tokens",
        "llm_max_output_tokens_retry_ceiling",
        mode="before",
    )
    @classmethod
    def _validate_positive_token_limits(cls, value: int) -> int:
        tokens = int(value)
        if tokens < 64:
            raise ValueError("Token limit must be >= 64")
        return tokens

    @model_validator(mode="after")
    def _resolve_paths(self) -> "Settings":
        if self.local_db_dir is not None:
            resolved = self._normalize_path(self.local_db_dir)
            self.local_db_dir = resolved
            self.db_dir = resolved
        else:
            self.db_dir = self._normalize_path(self.db_dir)

        self.tts_cache_dir = self._normalize_path(self.tts_cache_dir)
        self.service_db_path = self._normalize_path(self.service_db_path)
        self.shared_inventory_db_path = self._normalize_path(self.shared_inventory_db_path)
        self.llm_trace_db_path = self._normalize_path(self.llm_trace_db_path)
        self.llm_trace_dir = self._normalize_path(self.llm_trace_dir)
        if self.codex_home_dir is not None:
            self.codex_home_dir = self._normalize_path(self.codex_home_dir)
        if self.google_service_account_key_path is not None:
            self.google_service_account_key_path = self._normalize_path(
                self.google_service_account_key_path
            )
        self.google_vertex_location = self.google_vertex_location.strip().lower()
        return self

    @property
    def reasoning_effort(self) -> str:
        """Return the validated effort for the selected text provider."""
        return {
            "codex": self.codex_reasoning_effort,
            "openai": self.openai_reasoning_effort,
            "google": self.google_reasoning_effort,
        }[self.llm_provider]

    @property
    def topic_seeds_reasoning_effort(self) -> str:
        """Use the selected provider's single reasoning policy for topic seeds."""
        return self.reasoning_effort

    @staticmethod
    def _normalize_path(path: Path) -> Path:
        expanded = path.expanduser()
        if not expanded.is_absolute():
            expanded = PROJECT_ROOT / expanded
        return expanded.resolve()
