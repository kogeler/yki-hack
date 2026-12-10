"""Unit tests for semantic LLM thread-scope identity."""

import pytest

from yki.llm.thread_scope import LLMThreadScope


def test_thread_scope_normalizes_storage_identity():
    assert LLMThreadScope.shared_content(
        topic_id=" greetings.basic_hello ",
        cefr_level="a1",
        mode="YKI",
    ).as_dict() == {
        "scope_kind": "shared_content",
        "user_id": 0,
        "topic_id": "greetings.basic_hello",
        "cefr_level": "A1",
        "mode": "yki",
    }


def test_feedback_scope_requires_positive_user_and_content_forbids_user():
    with pytest.raises(ValueError, match="positive user_id"):
        LLMThreadScope.learner_feedback(
            user_id=0,
            topic_id="greetings.basic_hello",
            cefr_level="A1",
            mode="yki",
        )
    with pytest.raises(ValueError, match="must not contain user_id"):
        LLMThreadScope(
            scope_kind="shared_content",
            user_id=111,
            topic_id="greetings.basic_hello",
            cefr_level="A1",
            mode="yki",
        )
