"""Cross-database outbox forwarding and managed-user demand reconciliation."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from yki.core.learning_state import OutboxEvent, OutboxEventKind
from yki.db.manager import DBManager
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import REPAIR_DEMAND_SOURCE_PREFIX, FormSupplyDemandSpec
from yki.defaults import DEFAULT_DEMAND_SOURCE_LEASE_DAYS

AfterCentralApplyHook = Callable[[str], Awaitable[None] | None]
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class DemandForwardingResult:
    delivered: int
    failed: int
    reconciled_users: int = 0
    active_pairs: int = 0


class DemandForwarder:
    """Apply user-owned desired effects centrally with at-least-once replay."""

    def __init__(
        self,
        *,
        db_manager: DBManager,
        shared_repo: SharedInventoryRepo,
        service_repo: ServiceRepo,
        requester_namespace: str,
        after_central_apply: AfterCentralApplyHook | None = None,
    ) -> None:
        if not requester_namespace.strip():
            raise ValueError("requester_namespace must not be empty")
        self._db_manager = db_manager
        self._shared_repo = shared_repo
        self._service_repo = service_repo
        self._namespace = requester_namespace
        self._after_central_apply = after_central_apply

    def requester_key(self, user_id: int) -> str:
        return "rq:" + self._digest(f"requester:{user_id}")

    async def forward_pending_outboxes(
        self, *, now: datetime, limit_per_user: int = 100
    ) -> DemandForwardingResult:
        if limit_per_user < 1:
            raise ValueError("outbox limit per user must be positive")
        delivered = 0
        failed = 0
        for user_id in self._db_manager.list_user_ids():
            db = await self._db_manager.get_db(user_id, create=False)
            if db is None:
                continue
            user_repo = UserRepo(db)
            rows = await user_repo.list_pending_outbox(now=now, limit=limit_per_user)
            for row in rows:
                event_key = str(row["event_key"])
                try:
                    event_kind = str(row["event_kind"])
                    payload = json.loads(str(row["payload_json"]))
                    if not isinstance(payload, dict):
                        raise ValueError("outbox payload must be an object")
                    event = OutboxEvent(
                        event_key=event_key,
                        event_kind=self._event_kind(event_kind),
                        payload=payload,
                    )
                    if event_kind in {"anchor_hwm", "form_demand"} and not (
                        await user_repo.can_forward_generation_outbox(event)
                    ):
                        await user_repo.mark_outbox_delivered(event_key, at=now)
                        delivered += 1
                        LOGGER.info(
                            "Discarded denied or unadmitted generation outbox "
                            "user_id=%s event_kind=%s event_key=%s",
                            user_id,
                            event_kind,
                            event_key,
                        )
                        continue
                    await self._apply_event(
                        requester_key=self.requester_key(user_id),
                        event_key=event_key,
                        event_kind=event_kind,
                        payload=payload,
                        now=now,
                    )
                    if self._after_central_apply is not None:
                        outcome = self._after_central_apply(event_key)
                        if inspect.isawaitable(outcome):
                            await outcome
                    await user_repo.mark_outbox_delivered(event_key, at=now)
                    delivered += 1
                except Exception as exc:
                    await user_repo.mark_outbox_failed(
                        event_key,
                        error=f"{type(exc).__name__}: {exc}",
                        next_attempt_at=now + timedelta(minutes=1),
                        at=now,
                    )
                    failed += 1
        return DemandForwardingResult(delivered=delivered, failed=failed)

    async def reconcile_all_managed_users(self, *, now: datetime) -> DemandForwardingResult:
        """Renew desired state from every on-disk user DB, including inactive users."""
        requester_keys: set[str] = set()
        pair_counts: Counter[int] = Counter()
        reconciled = 0
        lease_expires = (now + timedelta(days=DEFAULT_DEMAND_SOURCE_LEASE_DAYS)).isoformat()
        reconciliation_id = "scan:" + self._digest(now.isoformat())

        for user_id in self._db_manager.list_user_ids():
            db = await self._db_manager.get_db(user_id, create=False)
            if db is None:
                continue
            requester_key = self.requester_key(user_id)
            requester_keys.add(requester_key)
            user_repo = UserRepo(db)
            access_allowed = await user_repo.is_telegram_access_allowed()
            if not access_allowed:
                await self._service_repo.withdraw_requester_sources(
                    requester_key=requester_key,
                    reconciliation_id=f"access-denied:{reconciliation_id}",
                    now=now.isoformat(),
                )
                reconciled += 1
                continue
            snapshot = await user_repo.load_scheduler_state(now=now)
            mode = await user_repo.get_mode()
            selected_topics = set(await user_repo.get_topics())
            user_pairs = {
                pair.pair_id
                for pair in snapshot.pairs
                if mode is not None and pair.mode == mode and pair.topic_id in selected_topics
            }
            if mode is not None:
                for topic_id in selected_topics:
                    pair = await self._shared_repo.get_learning_pair(
                        topic_id=topic_id,
                        mode=mode,
                    )
                    if pair is not None:
                        user_pairs.add(pair.id)
            quota_enabled = await user_repo.is_generation_quota_enabled()
            active_supply_pairs = user_pairs
            if quota_enabled:
                admitted_pair_ids = await user_repo.list_admitted_generation_pair_ids()
                active_supply_pairs = user_pairs & admitted_pair_ids
            pending_lemmas = tuple(
                lemma
                for lemma in snapshot.lemmas
                if lemma.pair_id in user_pairs and lemma.pending_learning_item_id is not None
            )
            if quota_enabled:
                admitted_form_keys = await user_repo.list_admitted_generation_form_keys()
                pending_lemmas = tuple(
                    lemma
                    for lemma in pending_lemmas
                    if (
                        lemma.pair_id,
                        int(lemma.pending_learning_item_id),
                    )
                    in admitted_form_keys
                )
            pending_item_ids = tuple(
                int(lemma.pending_learning_item_id) for lemma in pending_lemmas
            )
            ready_items = await self._shared_repo.hydrate_items(pending_item_ids)
            desired = tuple(
                FormSupplyDemandSpec(
                    pair_id=lemma.pair_id,
                    learning_item_id=int(lemma.pending_learning_item_id),
                    source_key=self._form_source_key(
                        requester_key=requester_key,
                        pair_id=lemma.pair_id,
                        learning_item_id=int(lemma.pending_learning_item_id),
                        demand_generation=(
                            lemma.pending_eligible_at.isoformat()
                            if lemma.pending_eligible_at is not None
                            else "pending"
                        ),
                    ),
                    urgency=0,
                    availability_checked=True,
                    ready_card_version_id=(
                        ready_items[int(lemma.pending_learning_item_id)].card_version_id
                        if int(lemma.pending_learning_item_id) in ready_items
                        else None
                    ),
                )
                for lemma in pending_lemmas
            )
            await self._service_repo.reconcile_requester_demands(
                requester_key=requester_key,
                request_generation=self._requester_generation(requester_key),
                desired=desired,
                lease_expires_at=lease_expires,
                reconciliation_id=reconciliation_id,
                immediate_withdraw_absent=quota_enabled,
                grace_source_prefixes=((REPAIR_DEMAND_SOURCE_PREFIX,) if quota_enabled else ()),
                now=now.isoformat(),
            )

            pair_counts.update(active_supply_pairs)
            reconciled += 1

        for requester_key in await self._service_repo.list_active_demand_requester_keys():
            if requester_key in requester_keys:
                continue
            await self._service_repo.reconcile_requester_demands(
                requester_key=requester_key,
                request_generation=self._requester_generation(requester_key),
                desired=(),
                lease_expires_at=lease_expires,
                reconciliation_id=reconciliation_id,
                now=now.isoformat(),
            )
        await self._service_repo.expire_reconciled_absent_demand_sources(now=now.isoformat())
        await self._shared_repo.replace_active_learning_pairs(dict(pair_counts))
        return DemandForwardingResult(
            delivered=0,
            failed=0,
            reconciled_users=reconciled,
            active_pairs=len(pair_counts),
        )

    async def withdraw_user(self, user_id: int, *, now: datetime) -> str:
        """Withdraw one requester's central sources before its user DB is deleted."""
        requester_key = self.requester_key(user_id)
        await self._service_repo.withdraw_requester_sources(
            requester_key=requester_key,
            reconciliation_id=f"user-reset:{user_id}:{now.isoformat()}",
            now=now.isoformat(),
        )
        return requester_key

    async def _apply_event(
        self,
        *,
        requester_key: str,
        event_key: str,
        event_kind: str,
        payload: dict[str, object],
        now: datetime,
    ) -> None:
        kind = self._event_kind(event_kind)
        pair_id = self._positive_int(payload, "pair_id")
        if kind == "anchor_hwm":
            rank = self._positive_int(payload, "rank")
            await self._shared_repo.advance_requested_high_watermark(pair_id, rank)
            return
        if kind == "pair_deactivate":
            await self._service_repo.withdraw_requester_pair_sources(
                requester_key=requester_key,
                pair_id=pair_id,
                reconciliation_id=event_key,
                now=now.isoformat(),
            )
            return

        learning_item_id = self._positive_int(payload, "learning_item_id")
        demand_generation = str(payload.get("demand_generation") or "1")
        source_key = self._form_source_key(
            requester_key=requester_key,
            pair_id=pair_id,
            learning_item_id=learning_item_id,
            demand_generation=demand_generation,
        )
        if kind == "demand_cancel":
            await self._service_repo.withdraw_form_supply_demand_source(
                source_key,
                reconciliation_id=event_key,
                now=now.isoformat(),
            )
            return

        urgency = int(payload.get("urgency", 0))
        ready_items = await self._shared_repo.hydrate_items([learning_item_id])
        ready_card_version_id = (
            ready_items[learning_item_id].card_version_id
            if learning_item_id in ready_items
            else None
        )
        await self._service_repo.upsert_form_supply_demand_source(
            pair_id=pair_id,
            learning_item_id=learning_item_id,
            requester_key=requester_key,
            request_generation=self._requester_generation(requester_key),
            source_key=source_key,
            urgency=urgency,
            lease_expires_at=(now + timedelta(days=DEFAULT_DEMAND_SOURCE_LEASE_DAYS)).isoformat(),
            availability_checked=True,
            ready_card_version_id=ready_card_version_id,
            now=now.isoformat(),
        )

    def _form_source_key(
        self,
        *,
        requester_key: str,
        pair_id: int,
        learning_item_id: int,
        demand_generation: str,
    ) -> str:
        prefix = REPAIR_DEMAND_SOURCE_PREFIX if demand_generation == "repair" else "src:"
        return prefix + self._digest(
            f"{requester_key}:{pair_id}:{learning_item_id}:{demand_generation}"
        )

    def _requester_generation(self, requester_key: str) -> str:
        return "gen:" + self._digest(f"generation:{requester_key}")

    def _digest(self, value: str) -> str:
        return hashlib.sha256(f"{self._namespace}:{value}".encode()).hexdigest()

    @staticmethod
    def _positive_int(payload: dict[str, object], field: str) -> int:
        value = payload.get(field)
        if isinstance(value, bool):
            raise ValueError(f"{field} must be a positive integer")
        try:
            parsed = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} must be a positive integer") from exc
        if parsed <= 0:
            raise ValueError(f"{field} must be a positive integer")
        return parsed

    @staticmethod
    def _event_kind(value: str) -> OutboxEventKind:
        if value not in {
            "anchor_hwm",
            "form_demand",
            "demand_cancel",
            "pair_deactivate",
        }:
            raise ValueError(f"unsupported outbox event kind: {value}")
        return value  # type: ignore[return-value]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
