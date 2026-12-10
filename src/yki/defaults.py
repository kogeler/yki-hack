"""Centralized default values used across config, runtime wiring, and tests."""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Telegram
AllowedUserSelector = int | str
DEFAULT_TELEGRAM_TOKEN = ""
DEFAULT_ALLOWED_USER_IDS: tuple[AllowedUserSelector, ...] = ()
DEFAULT_UNTRUSTED_USER_IDS: tuple[AllowedUserSelector, ...] = ()
DEFAULT_UNTRUSTED_GENERATION_LIMIT_24H = 5
UNTRUSTED_GENERATION_WINDOW_HOURS = 24

# OpenAI
DEFAULT_OPENAI_API_KEY = ""
DEFAULT_TEXT_MODEL = "gpt-5.6-sol"
DEFAULT_STT_MODEL = "gpt-transcribe"
DEFAULT_TTS_MODEL = "gpt-4o-mini-tts"
# Optional explicit Codex runtime home. ``None`` preserves the logged-in local
# Codex installation for developer and live-test runs. Deployments set this to
# the application data mount so persisted threads survive container restarts.
DEFAULT_CODEX_HOME_DIR: Path | None = None
# Provider-specific reasoning controls intentionally have different accepted
# value sets. ``DEFAULT_REASONING_EFFORT`` is only the provider-neutral protocol
# fallback used by test fakes and generic orchestration; runtime wiring always
# selects one of the three provider-specific settings below.
CODEX_REASONING_EFFORTS: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
)
OPENAI_REASONING_EFFORTS: tuple[str, ...] = (
    "none",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
GOOGLE_REASONING_EFFORTS: tuple[str, ...] = ("low", "medium", "high")
DEFAULT_CODEX_REASONING_EFFORT = "xhigh"
DEFAULT_OPENAI_REASONING_EFFORT = "xhigh"
DEFAULT_GOOGLE_REASONING_EFFORT = "high"
DEFAULT_REASONING_EFFORT = "high"
DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS = 1024
DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS = 6144
DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS = 2048
DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS = 8192
DEFAULT_PREFETCH_UNIT_MAX_OUTPUT_TOKENS = 12288
DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING = 15360

# LLM provider selection
DEFAULT_LLM_PROVIDER = "codex"
ALLOWED_LLM_PROVIDERS: tuple[str, ...] = ("codex", "openai", "google")

# Google Vertex AI (OpenAI-compatible endpoint)
DEFAULT_GOOGLE_SERVICE_ACCOUNT_KEY_PATH: Path | None = Path("google-service-account.json")
DEFAULT_GOOGLE_VERTEX_LOCATION = "global"
DEFAULT_GOOGLE_TEXT_MODEL = "google/gemini-3.1-pro-preview"
VERTEX_OPENAI_BASE_URL_TEMPLATE = "https://aiplatform.googleapis.com/v1/projects/{project_id}/locations/{location}/endpoints/openapi"
GOOGLE_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

# Google Batch API
DEFAULT_GOOGLE_BATCH_POLL_INTERVAL_SEC = 30.0
DEFAULT_GOOGLE_BATCH_GCS_BUCKET = ""

# Storage
DEFAULT_DB_DIR = PROJECT_ROOT / "data" / "users"
DEFAULT_LOCAL_DB_DIR: Path | None = None
DEFAULT_TTS_CACHE_DIR = PROJECT_ROOT / "data" / "tts_cache"
DEFAULT_SERVICE_DB_PATH = PROJECT_ROOT / "data" / "service.sqlite"
DEFAULT_SHARED_INVENTORY_DB_PATH = PROJECT_ROOT / "data" / "shared_pool.sqlite"
DEFAULT_LLM_TRACE_DB_PATH = PROJECT_ROOT / "data" / "llm_trace.sqlite"
DEFAULT_LLM_TRACE_DIR = PROJECT_ROOT / "data" / "llm_traces"
DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE = 6
DEFAULT_ANCHOR_PREFETCH_AHEAD = 3
DEFAULT_SUPPLY_WORKER_COUNT = 2
DEFAULT_ANCHOR_CANDIDATE_MAX_FAILURES = 3
DEFAULT_SUPPLY_PAIR_BATCH_CAP = 2
DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC = 5.0
DEFAULT_DEMAND_SOURCE_LEASE_DAYS = 14
DEFAULT_CONTENT_POLICY_VERSION = "learning-unit-v2"
DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC = 60.0

# Progressive learning policy (immutable product defaults)
DEFAULT_NOVEL_NEW_LEMMA_RUN = 3
DEFAULT_MAX_FORM_DEBT = 8
DEFAULT_FORM_STARVATION_NOVEL_DECISIONS = 8
DEFAULT_FORM_STARVATION_DAYS = 7
DEFAULT_MAX_CONSECUTIVE_KNOWN_FORMS = 1
DEFAULT_HARD_OVERDUE_REVIEW_DAYS = 7
DEFAULT_REVIEW_MEDIUM_BACKLOG = 6
DEFAULT_REVIEW_HEAVY_BACKLOG = 12
DEFAULT_FORM_STAGE_ACTIVITY_GAPS: dict[str, int] = {
    "core": 3,
    "common": 8,
    "secondary": 24,
    "rare": 60,
}
DEFAULT_FORM_STAGE_DAY_GAPS: dict[str, int] = {
    "core": 0,
    "common": 2,
    "secondary": 7,
    "rare": 30,
}
DEFAULT_FORM_STAGE_OPEN_DAY_GAPS: dict[str, int] = {
    "common": 2,
    "secondary": 14,
    "rare": 45,
}
DEFAULT_FORM_STAGE_ESCAPE_ACTIVITY_GAPS: dict[str, int] = {
    "common": 24,
    "secondary": 80,
    "rare": 200,
}
DEFAULT_FORM_STAGE_ESCAPE_DAY_GAPS: dict[str, int] = {
    "common": 14,
    "secondary": 60,
    "rare": 180,
}

# Korp API
DEFAULT_KORP_BASE_URL = "https://www.kielipankki.fi/korp/cgi-bin/korp/korp.cgi"
KORP_FREQUENCY_STRATEGY_COUNT_WITH_FALLBACK = "count_with_fallback"
KORP_FREQUENCY_STRATEGY_QUERY_HITS = "query_hits"
KORP_FREQUENCY_STRATEGIES: tuple[str, ...] = (
    KORP_FREQUENCY_STRATEGY_COUNT_WITH_FALLBACK,
    KORP_FREQUENCY_STRATEGY_QUERY_HITS,
)
DEFAULT_KORP_FREQUENCY_STRATEGY = KORP_FREQUENCY_STRATEGY_COUNT_WITH_FALLBACK

# Logging
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_APP_LOG_LEVEL = "INFO"
