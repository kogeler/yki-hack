"""Telegram Application bootstrap and wiring."""

from __future__ import annotations

import inspect
import logging

from telegram import BotCommand, MenuButtonCommands
from telegram.error import NetworkError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from yki.audio.tts import OpenAITTSService
from yki.bot.conversation import (
    answer_handler,
    build_session_conversation,
    session_stop_callback,
    session_tts_callback,
    stop_lesson_handler,
)
from yki.bot.handlers import (
    AVAILABLE_COMMANDS,
    grammar_notes_callback,
    grammar_notes_handler,
    help_handler,
    mode_callback,
    mode_handler,
    reset_callback,
    reset_handler,
    start_handler,
    stats_handler,
    topics_callback,
    topics_handler,
    tts_speed_callback,
    tts_speed_handler,
    unknown_command_handler,
)
from yki.config import Settings
from yki.core.corpus_profiles import default_corpus_profiles_for_mode
from yki.core.lemma_form_catalog import LemmaFormCatalog
from yki.core.models import Mode
from yki.core.prefetch import SharedSupplyService
from yki.core.prefetch.runtime import RuntimeSupplyAdapter, RuntimeSupplyTuning
from yki.core.themes import ThemeCatalog
from yki.db.llm_trace_repo import LLMTraceRepo
from yki.db.manager import DBManager
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.korp.client import HttpKorpClient
from yki.llm.client import GoogleLLMClient, OpenAILLMClient
from yki.llm.client import LLMClient
from yki.llm.batch_collector import BatchLLMCollector
from yki.llm.codex_client import CodexLLMClient
from yki.llm.trace_sink import LLMTraceSink

LOGGER = logging.getLogger(__name__)
GET_UPDATES_CONNECT_TIMEOUT_SEC = 10.0
GET_UPDATES_READ_TIMEOUT_SEC = 35.0
GET_UPDATES_WRITE_TIMEOUT_SEC = 10.0
GET_UPDATES_POOL_TIMEOUT_SEC = 5.0
BOT_REQUEST_CONNECT_TIMEOUT_SEC = 10.0
BOT_REQUEST_READ_TIMEOUT_SEC = 35.0
BOT_REQUEST_WRITE_TIMEOUT_SEC = 10.0
BOT_REQUEST_POOL_TIMEOUT_SEC = 5.0


async def _post_init(app: Application) -> None:
    commands = [
        BotCommand(command=command.lstrip("/"), description=description)
        for command, description in AVAILABLE_COMMANDS
    ]
    await app.bot.set_my_commands(commands)
    await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    await _sync_access_classifications(app)
    supply: SharedSupplyService | None = app.bot_data.get("supply")
    if supply is not None:
        await supply.start()
    LOGGER.info("Telegram bot commands/menu configured count=%d", len(commands))


async def _sync_access_classifications(app: Application) -> None:
    """Recompute durable access classes before startup supply reconciliation.

    Telegram does not expose usernames at process startup, so handle selectors
    use the last username observed by the middleware. A pre-existing database
    with no identity observation stays restricted whenever an untrusted handle
    selector could overlap a trusted numeric ID.
    """
    db_manager: DBManager | None = app.bot_data.get("db_manager")
    if db_manager is None:
        return
    trusted_ids: set[int] = app.bot_data.get("allowed_ids", set())
    trusted_usernames: set[str] = app.bot_data.get("allowed_usernames", set())
    untrusted_ids: set[int] = app.bot_data.get("untrusted_ids", set())
    untrusted_usernames: set[str] = app.bot_data.get("untrusted_usernames", set())
    for user_id in db_manager.list_user_ids():
        db = await db_manager.get_db(user_id, create=False)
        if db is None:
            continue
        repo = UserRepo(db)
        access = await repo.get_telegram_access_state()
        username = access.username
        untrusted_match = user_id in untrusted_ids or (
            username is not None and username in untrusted_usernames
        )
        trusted_match = user_id in trusted_ids or (
            username is not None and username in trusted_usernames
        )
        identity_unknown_for_overlap = not access.username_observed and bool(untrusted_usernames)
        access_allowed = trusted_match or untrusted_match
        quota_enabled = untrusted_match or not trusted_match or identity_unknown_for_overlap
        await repo.set_telegram_access_flags(
            access_allowed=access_allowed,
            generation_quota_enabled=quota_enabled,
        )


async def _application_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    update_id = getattr(update, "update_id", None)
    exc = context.error
    if isinstance(exc, NetworkError):
        LOGGER.warning(
            "Telegram network error update_id=%s exc_type=%s details=%s",
            update_id,
            type(exc).__name__,
            exc,
        )
        return
    if isinstance(exc, RuntimeError) and str(exc) in {
        "Event loop is closed",
        "coroutine ignored GeneratorExit",
    }:
        LOGGER.warning(
            "Ignoring runtime error during shutdown update_id=%s exc_type=%s details=%s",
            update_id,
            type(exc).__name__,
            exc,
        )
        return
    LOGGER.exception(
        "Unhandled Telegram update error update_id=%s exc_type=%s",
        update_id,
        type(exc).__name__ if exc is not None else "NoneType",
        exc_info=exc,
    )


async def _close_if_supported(
    resource: object,
    *,
    name: str,
    method_name: str = "close",
) -> None:
    close_method = getattr(resource, method_name, None)
    if close_method is None:
        return
    try:
        maybe_awaitable = close_method()
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable
    except Exception:
        LOGGER.exception("Failed to close resource '%s'", name)


async def _shutdown_resources(app: Application) -> None:
    await _close_if_supported(app.bot_data.get("supply"), name="supply", method_name="stop")
    # Provider shutdown may still archive/finalize attempts in the shared service
    # repository, so that repository must outlive the LLM client.
    await _close_if_supported(app.bot_data.get("llm"), name="llm")
    await _close_if_supported(app.bot_data.get("service_repo"), name="service_repo")
    await _close_if_supported(app.bot_data.get("tts"), name="tts")
    await _close_if_supported(app.bot_data.get("korp"), name="korp")
    await _close_if_supported(app.bot_data.get("trace_sink"), name="trace_sink")
    await _close_if_supported(
        app.bot_data.get("shared_inventory"),
        name="shared_inventory",
    )
    await _close_if_supported(
        app.bot_data.get("db_manager"),
        name="db_manager",
        method_name="close_all",
    )


def _build_llm_client(
    settings: Settings,
    trace_sink: LLMTraceSink | None = None,
    service_repo: ServiceRepo | None = None,
) -> GoogleLLMClient | OpenAILLMClient | CodexLLMClient:
    if settings.llm_provider == "codex":
        LOGGER.info("LLM provider: Codex SDK (model=%s)", settings.text_model)
        return CodexLLMClient(
            thread_store=service_repo or ServiceRepo(settings.service_db_path),
            model=settings.text_model,
            max_output_tokens_retry_ceiling=settings.llm_max_output_tokens_retry_ceiling,
            trace_sink=trace_sink,
            codex_home_dir=settings.codex_home_dir,
        )

    if settings.llm_provider == "google":
        if settings.google_service_account_key_path is None:
            raise ValueError(
                "YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH must be set when YKI_LLM_PROVIDER=google"
            )
        LOGGER.info(
            "LLM provider: Google Vertex AI (model=%s location=%s)",
            settings.google_text_model,
            settings.google_vertex_location,
        )
        return GoogleLLMClient(
            service_account_key_path=settings.google_service_account_key_path,
            location=settings.google_vertex_location,
            model=settings.google_text_model,
            max_output_tokens_retry_ceiling=settings.llm_max_output_tokens_retry_ceiling,
            batch_gcs_bucket_name=settings.google_batch_gcs_bucket,
            batch_poll_interval_sec=settings.google_batch_poll_interval_sec,
            trace_sink=trace_sink,
        )

    if not settings.openai_api_key:
        raise ValueError("YKI_OPENAI_API_KEY must be set when YKI_LLM_PROVIDER=openai")
    LOGGER.info("LLM provider: OpenAI (model=%s)", settings.text_model)
    return OpenAILLMClient(
        api_key=settings.openai_api_key,
        model=settings.text_model,
        max_output_tokens_retry_ceiling=settings.llm_max_output_tokens_retry_ceiling,
        trace_sink=trace_sink,
    )


def _build_supply_service(
    settings: Settings,
    *,
    store: ServiceRepo,
    db_manager: DBManager,
    shared_inventory: SharedInventoryRepo,
    llm: LLMClient,
    themes: ThemeCatalog,
    korp: HttpKorpClient,
    batch_collector: BatchLLMCollector | None = None,
) -> SharedSupplyService:
    """Build the bounded shared-supply lifecycle facade."""
    runtime = RuntimeSupplyAdapter(
        store=store,
        shared=shared_inventory,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=korp,
        tuning=RuntimeSupplyTuning(
            provider=settings.llm_provider,
            effort=settings.reasoning_effort,
            topic_seeds_effort=settings.topic_seeds_reasoning_effort,
            unit_max_tokens=settings.prefetch_unit_max_output_tokens,
            topic_seeds_max_tokens=settings.topic_seeds_max_output_tokens,
            lemma_type_max_tokens=settings.lemma_type_max_output_tokens,
            lemma_forms_max_tokens=settings.lemma_forms_max_output_tokens,
        ),
        batch_collector=batch_collector,
    )
    return SharedSupplyService(
        store=store,
        db_manager=db_manager,
        shared_inventory=shared_inventory,
        candidate_executor=runtime,
        recovery_card_executor=runtime.card_executor,
        initial_anchor_bootstrap_size=settings.initial_anchor_bootstrap_size,
        anchor_prefetch_ahead=settings.anchor_prefetch_ahead,
        worker_count=settings.supply_worker_count,
    )


def create_application(settings: Settings) -> Application:
    """Build and configure the Telegram bot Application."""
    if not settings.openai_api_key.strip():
        raise ValueError("YKI_OPENAI_API_KEY must be set for the bot's TTS feature")
    LOGGER.info("Creating Telegram application")
    LOGGER.debug(
        "App config: db_dir=%s tts_cache_dir=%s service_db=%s initial_anchor_target=%d anchor_ahead=%d supply_workers=%d trusted_users=%d untrusted_users=%d untrusted_generation_limit_24h=%d model=%s google_location=%s korp_base_url=%s korp_frequency_strategy=%s efforts(unit=%s seeds=%s) tokens(feedback=%d seeds=%d lemma_type=%d forms=%d prefetch=%d retry_ceiling=%d)",
        settings.db_dir,
        settings.tts_cache_dir,
        settings.service_db_path,
        settings.initial_anchor_bootstrap_size,
        settings.anchor_prefetch_ahead,
        settings.supply_worker_count,
        len(settings.allowed_user_ids),
        len(settings.untrusted_user_ids),
        settings.untrusted_generation_limit_24h,
        settings.google_text_model if settings.llm_provider == "google" else settings.text_model,
        settings.google_vertex_location if settings.llm_provider == "google" else "n/a",
        settings.korp_base_url,
        settings.korp_frequency_strategy,
        settings.reasoning_effort,
        settings.topic_seeds_reasoning_effort,
        settings.feedback_max_output_tokens,
        settings.topic_seeds_max_output_tokens,
        settings.lemma_type_max_output_tokens,
        settings.lemma_forms_max_output_tokens,
        settings.prefetch_unit_max_output_tokens,
        settings.llm_max_output_tokens_retry_ceiling,
    )

    builder = (
        Application.builder()
        .token(settings.telegram_token)
        .get_updates_connect_timeout(GET_UPDATES_CONNECT_TIMEOUT_SEC)
        .get_updates_read_timeout(GET_UPDATES_READ_TIMEOUT_SEC)
        .get_updates_write_timeout(GET_UPDATES_WRITE_TIMEOUT_SEC)
        .get_updates_pool_timeout(GET_UPDATES_POOL_TIMEOUT_SEC)
        .connect_timeout(BOT_REQUEST_CONNECT_TIMEOUT_SEC)
        .read_timeout(BOT_REQUEST_READ_TIMEOUT_SEC)
        .write_timeout(BOT_REQUEST_WRITE_TIMEOUT_SEC)
        .pool_timeout(BOT_REQUEST_POOL_TIMEOUT_SEC)
        .post_init(_post_init)
        .post_shutdown(_shutdown_resources)
    )
    app = builder.build()
    app.add_error_handler(_application_error_handler)

    trace_repo = LLMTraceRepo(settings.llm_trace_db_path, settings.llm_trace_dir)
    trace_sink = LLMTraceSink(trace_repo)
    LOGGER.info(
        "LLM trace storage configured db=%s dir=%s",
        settings.llm_trace_db_path,
        settings.llm_trace_dir,
    )

    db_manager = DBManager(settings.db_dir)
    service_repo = ServiceRepo(settings.service_db_path)
    llm = _build_llm_client(
        settings,
        trace_sink=trace_sink,
        service_repo=service_repo,
    )
    catalog = ThemeCatalog.load()

    shared_inventory = SharedInventoryRepo(settings.shared_inventory_db_path)
    korp = HttpKorpClient(
        base_url=settings.korp_base_url,
        frequency_strategy=settings.korp_frequency_strategy,
    )
    yki_corpora = [profile.corpus for profile in default_corpus_profiles_for_mode(Mode.YKI)]
    real_life_corpora = [
        profile.corpus for profile in default_corpus_profiles_for_mode(Mode.REAL_LIFE)
    ]

    # Store shared resources in bot_data
    app.bot_data["trace_sink"] = trace_sink
    app.bot_data["db_manager"] = db_manager
    app.bot_data["service_repo"] = service_repo
    app.bot_data["shared_inventory"] = shared_inventory
    app.bot_data["allowed_ids"] = {
        selector for selector in settings.allowed_user_ids if type(selector) is int
    }
    app.bot_data["allowed_usernames"] = {
        selector for selector in settings.allowed_user_ids if isinstance(selector, str)
    }
    app.bot_data["untrusted_ids"] = {
        selector for selector in settings.untrusted_user_ids if type(selector) is int
    }
    app.bot_data["untrusted_usernames"] = {
        selector for selector in settings.untrusted_user_ids if isinstance(selector, str)
    }
    app.bot_data["untrusted_generation_limit_24h"] = settings.untrusted_generation_limit_24h
    app.bot_data["catalog"] = catalog
    app.bot_data["korp"] = korp
    app.bot_data["korp_yki_corpora"] = yki_corpora
    app.bot_data["korp_real_life_corpora"] = real_life_corpora
    app.bot_data["llm"] = llm
    app.bot_data["tts"] = OpenAITTSService(
        api_key=settings.openai_api_key,
        model=settings.tts_model,
        cache_dir=settings.tts_cache_dir,
    )
    batch_collector = None
    if settings.llm_provider == "google" and isinstance(llm, GoogleLLMClient):
        batch_collector = llm.create_batch_collector(
            gcs_bucket_name=settings.google_batch_gcs_bucket,
            poll_interval_sec=settings.google_batch_poll_interval_sec,
        )
        LOGGER.info(
            "Google Batch API configured bucket=%s (auto-created if missing) poll_interval=%.0fs",
            batch_collector.gcs_bucket_name,
            settings.google_batch_poll_interval_sec,
        )
    app.bot_data["batch_collector"] = batch_collector

    supply = _build_supply_service(
        settings,
        store=service_repo,
        db_manager=db_manager,
        shared_inventory=shared_inventory,
        llm=llm,
        themes=catalog,
        korp=korp,
        batch_collector=batch_collector,
    )
    app.bot_data["supply"] = supply
    app.bot_data["effort"] = settings.reasoning_effort
    app.bot_data["topic_seeds_effort"] = settings.topic_seeds_reasoning_effort
    app.bot_data["feedback_max_tokens"] = settings.feedback_max_output_tokens
    app.bot_data["topic_seeds_max_tokens"] = settings.topic_seeds_max_output_tokens
    app.bot_data["lemma_forms_max_tokens"] = settings.lemma_forms_max_output_tokens

    # Register command handlers
    app.add_handler(CommandHandler("start", start_handler))
    app.add_handler(CommandHandler("help", help_handler))
    app.add_handler(CommandHandler("mode", mode_handler))
    app.add_handler(CommandHandler("topics", topics_handler))
    app.add_handler(CommandHandler("tts_speed", tts_speed_handler))
    app.add_handler(CommandHandler("grammar_notes", grammar_notes_handler))
    app.add_handler(CommandHandler("stats", stats_handler))
    app.add_handler(CommandHandler("reset", reset_handler))

    # Register callback query handlers
    app.add_handler(CallbackQueryHandler(mode_callback, pattern=r"^mode:"))
    app.add_handler(
        CallbackQueryHandler(
            topics_callback, pattern=r"^(cat:|cat_page:|topic:|back_to_cats|topics_done)"
        )
    )
    app.add_handler(CallbackQueryHandler(tts_speed_callback, pattern=r"^tts_speed:"))
    app.add_handler(CallbackQueryHandler(grammar_notes_callback, pattern=r"^grammar_notes:"))
    app.add_handler(CallbackQueryHandler(reset_callback, pattern=r"^(confirm|cancel):reset"))

    # Register conversation handler for /lesson and /review
    app.add_handler(build_session_conversation())
    # Recovery handlers: allow stop/tts and answer processing after bot restarts.
    app.add_handler(CallbackQueryHandler(session_tts_callback, pattern=r"^session:tts$"))
    app.add_handler(CallbackQueryHandler(session_stop_callback, pattern=r"^session:stop$"))
    app.add_handler(CommandHandler("stop_lesson", stop_lesson_handler))
    app.add_handler(CommandHandler("cancel", stop_lesson_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, answer_handler))

    # Unknown command fallback (must be last)
    app.add_handler(MessageHandler(filters.COMMAND, unknown_command_handler))

    LOGGER.info("Telegram application configured successfully")
    return app
