"""Semantic attribution scope for isolated provider attempts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

LLM_THREAD_SCOPE_SHARED_CONTENT = "shared_content"
LLM_THREAD_SCOPE_LEARNER_FEEDBACK = "learner_feedback"
LLMThreadScopeKind = Literal["shared_content", "learner_feedback"]


@dataclass(frozen=True, slots=True)
class LLMThreadScope:
    """Domain attribution carried by one or more isolated provider attempts."""

    scope_kind: LLMThreadScopeKind
    topic_id: str
    cefr_level: str
    mode: str
    user_id: int = 0

    def __post_init__(self) -> None:
        topic_id = self.topic_id.strip()
        cefr_level = self.cefr_level.strip().upper()
        mode = self.mode.strip().lower()
        if not topic_id:
            raise ValueError("topic_id must not be empty")
        if not cefr_level:
            raise ValueError("cefr_level must not be empty")
        if not mode:
            raise ValueError("mode must not be empty")
        if self.scope_kind == LLM_THREAD_SCOPE_SHARED_CONTENT:
            if self.user_id != 0:
                raise ValueError("shared-content thread scope must not contain user_id")
        elif self.scope_kind == LLM_THREAD_SCOPE_LEARNER_FEEDBACK:
            if self.user_id <= 0:
                raise ValueError("learner-feedback thread scope requires a positive user_id")
        else:
            raise ValueError(f"unsupported LLM thread scope kind: {self.scope_kind!r}")
        object.__setattr__(self, "topic_id", topic_id)
        object.__setattr__(self, "cefr_level", cefr_level)
        object.__setattr__(self, "mode", mode)

    @classmethod
    def shared_content(
        cls,
        *,
        topic_id: str,
        cefr_level: str,
        mode: str,
    ) -> LLMThreadScope:
        return cls(
            scope_kind=LLM_THREAD_SCOPE_SHARED_CONTENT,
            topic_id=topic_id,
            cefr_level=cefr_level,
            mode=mode,
        )

    @classmethod
    def learner_feedback(
        cls,
        *,
        user_id: int,
        topic_id: str,
        cefr_level: str,
        mode: str,
    ) -> LLMThreadScope:
        return cls(
            scope_kind=LLM_THREAD_SCOPE_LEARNER_FEEDBACK,
            user_id=user_id,
            topic_id=topic_id,
            cefr_level=cefr_level,
            mode=mode,
        )

    def as_dict(self) -> dict[str, str | int]:
        return {
            "scope_kind": self.scope_kind,
            "user_id": self.user_id,
            "topic_id": self.topic_id,
            "cefr_level": self.cefr_level,
            "mode": self.mode,
        }


@dataclass(frozen=True, slots=True)
class LLMThreadAttemptRecord:
    """Durable audit record for one isolated provider thread attempt."""

    provider_attempt_id: str
    provider: str
    thread_scope: LLMThreadScope
    task_id: str
    task_role: str
    prompt_fingerprint: str
    model: str
    thread_id: str
    lifecycle_state: str
    outcome: str = ""
    cleanup_error: str = ""
    created_at: str = ""
    updated_at: str = ""
    archived_at: str | None = None
