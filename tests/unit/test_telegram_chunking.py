"""Tests for production Telegram text chunking, especially with non-ASCII text."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from yki.bot.conversation import _send_html_message


def _make_context():
    bot = AsyncMock()
    bot.send_message = AsyncMock()
    return type("Context", (), {"bot": bot})()


@pytest.mark.asyncio
class TestSendTextChunking:
    async def test_short_message_sent_as_single_chunk(self):
        context = _make_context()
        await _send_html_message(context, chat_id=1, text="Hei!")
        context.bot.send_message.assert_called_once_with(
            chat_id=1,
            text="Hei!",
            reply_markup=None,
            parse_mode="HTML",
        )

    async def test_long_ascii_message_is_chunked(self):
        context = _make_context()
        text = "A" * 5000
        await _send_html_message(context, chat_id=1, text=text)
        assert context.bot.send_message.call_count == 2
        first_chunk = context.bot.send_message.call_args_list[0].kwargs["text"]
        second_chunk = context.bot.send_message.call_args_list[1].kwargs["text"]
        assert len(first_chunk) == 4096
        assert len(second_chunk) == 904

    async def test_reply_markup_only_on_last_chunk(self):
        context = _make_context()
        text = "X" * 5000
        markup = {"inline_keyboard": []}
        await _send_html_message(context, chat_id=1, text=text, reply_markup=markup)
        assert context.bot.send_message.call_count == 2
        assert context.bot.send_message.call_args_list[0].kwargs["reply_markup"] is None
        assert context.bot.send_message.call_args_list[1].kwargs["reply_markup"] is markup

    async def test_cyrillic_message_within_char_limit(self):
        context = _make_context()
        # 3000 Cyrillic chars = 6000 UTF-8 bytes, but Telegram limit is 4096 chars
        text = "Ж" * 3000
        await _send_html_message(context, chat_id=1, text=text)
        # Fits within 4096 char limit, so should be single chunk
        context.bot.send_message.assert_called_once()

    async def test_cyrillic_message_exceeds_char_limit(self):
        context = _make_context()
        text = "Ж" * 5000
        await _send_html_message(context, chat_id=1, text=text)
        assert context.bot.send_message.call_count == 2
        first_chunk = context.bot.send_message.call_args_list[0].kwargs["text"]
        assert len(first_chunk) == 4096

    async def test_exact_limit_no_split(self):
        context = _make_context()
        text = "A" * 4096
        await _send_html_message(context, chat_id=1, text=text)
        context.bot.send_message.assert_called_once()

    async def test_boundary_inside_bold_region_keeps_tags_balanced(self):
        """FF03.3: a boundary landing between <b> and </b> must rewind to
        before the opening tag — no chunk may carry an unbalanced tag
        (Telegram rejects it with BadRequest)."""
        context = _make_context()
        # The naive boundary at 4096 falls inside the bold content:
        # "A" * 4090 + "<b>Bol|d words here</b> ..."
        text = "A" * 4090 + "<b>Bold words here</b>" + " tail" * 40
        await _send_html_message(context, chat_id=1, text=text)

        chunks = [call.kwargs["text"] for call in context.bot.send_message.call_args_list]
        assert len(chunks) >= 2
        assert chunks[0] == "A" * 4090
        for chunk in chunks:
            assert chunk.count("<b>") == chunk.count("</b>"), (
                f"unbalanced <b> in chunk ending {chunk[-40:]!r}"
            )

    async def test_separator_boundary_inside_bold_region_keeps_tags_balanced(self):
        """FF03.3: same invariant when the boundary comes from a separator
        candidate inside the bold region rather than the hard limit."""
        context = _make_context()
        text = "A" * 4080 + " <b>Жирная метка со словами</b>" + " хвост" * 40
        await _send_html_message(context, chat_id=1, text=text)

        chunks = [call.kwargs["text"] for call in context.bot.send_message.call_args_list]
        assert len(chunks) >= 2
        for chunk in chunks:
            assert chunk.count("<b>") == chunk.count("</b>"), (
                f"unbalanced <b> in chunk ending {chunk[-40:]!r}"
            )

    async def test_all_chunks_stay_within_limit_with_tags(self):
        context = _make_context()
        text = ("слово " * 400 + "<b>метка: важно</b> ") * 4
        assert len(text) > 4096
        await _send_html_message(context, chat_id=1, text=text)

        chunks = [call.kwargs["text"] for call in context.bot.send_message.call_args_list]
        assert len(chunks) >= 2
        for chunk in chunks:
            assert len(chunk) <= 4096
            assert chunk.count("<b>") == chunk.count("</b>")
