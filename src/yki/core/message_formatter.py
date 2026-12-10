"""Formatting helpers for learner-facing session messages."""

from __future__ import annotations

import html

from yki.core.models import GrammarNoteLevel
from yki.core.unit_quality import sanitize_hints
from yki.llm.schemas import FeedbackOutput, LearningUnitOutput


class SessionMessageFormatter:
    """Formats session content for Telegram output."""

    def format_input_phase(self, unit: LearningUnitOutput) -> str:
        return (
            f"📖 <b>Диалог:</b>\n\n"
            f"{_escape(unit.dialogue_fi)}\n\n"
            f"<b>Перевод:</b>\n"
            f"{_escape(unit.dialogue_ru)}\n\n"
            f"🎯 <b>Целевая фраза:</b> "
            f"{_escape(unit.target_phrase_fi)} — {_escape(unit.target_phrase_ru)}"
        )

    def format_noticing_phase(
        self,
        unit: LearningUnitOutput,
        *,
        level: GrammarNoteLevel,
    ) -> str | None:
        if level is GrammarNoteLevel.OFF:
            return None
        note = (
            unit.grammar_note_advanced
            if level is GrammarNoteLevel.ADVANCED
            else unit.grammar_note_standard
        )
        return "📝 <b>На заметку:</b>\n\n" + _escape(note)

    def format_retrieval_phase(self, unit: LearningUnitOutput) -> str:
        text = f"✏️ <b>Задание:</b>\n\n{_escape(unit.exercise_prompt)}"
        hints = [_escape(hint) for hint in sanitize_hints(unit.hints)]
        if hints:
            hint_label = "Подсказка" if len(hints) == 1 else "Подсказки"
            text += f"\n\n💡 <b>{hint_label}:</b> " + "; ".join(hints)
        return text

    def format_feedback(self, feedback: FeedbackOutput) -> str:
        if feedback.is_correct:
            explanation = _escape(feedback.explanation_ru)
            return f"✅ {explanation}" if explanation else "✅ Верно."

        explanation = _escape(feedback.explanation_ru) or "Есть ошибка в ответе."
        correction = _escape(feedback.correction)
        if correction:
            return f"❌ {explanation}\nПравильный ответ: {correction}"
        return f"❌ {explanation}"

    @staticmethod
    def format_review_prompt(unit: LearningUnitOutput) -> str:
        prompt = _escape(unit.exercise_prompt)
        if not prompt:
            # Defensive fallback for invalid current data without a retrieval prompt.
            target_ru = _escape(unit.target_phrase_ru)
            if target_ru:
                prompt = f"Напиши по-фински: {target_ru}"
            else:
                prompt = "Напиши ответ по памяти."
        text = f"🔁 <b>Повторение:</b>\n\n{prompt}"
        target_ru = _escape(unit.target_phrase_ru)
        if unit.exercise_type == "fill_blank" and target_ru:
            text += f"\n\n💡 <b>Подсказка:</b> {target_ru}"
        return text

    @staticmethod
    def format_review_retry(feedback: FeedbackOutput) -> str:
        explanation = _escape(feedback.explanation_ru) or "Есть ошибка в ответе."
        correction = _escape(feedback.correction)
        correction_line = f"Правильный ответ: {correction}\n\n" if correction else ""
        return f"❌ {explanation}\n{correction_line}Повтори эту карточку ещё раз."


def _escape(text: str) -> str:
    return html.escape(text.strip())
