"""Quality rules and text normalization for generated learning units."""

from __future__ import annotations

import re

from yki.llm.schemas import (
    FINNISH_LEXEME_PATTERN,
    ConsonantGradationAssessment,
    LearningUnitOutput,
    UnitValidationIssue,
)

BLANK_PATTERN = re.compile(r"_{2,}")
KPT_GRADE_PATTERN = r"[A-Za-zÅÄÖåäöŠŽšž∅-]{1,12}"
KPT_ALTERNATION_PATTERN = re.compile(rf"KPT: {KPT_GRADE_PATTERN} → {KPT_GRADE_PATTERN}")
KPT_NAMED_ARROW_PATTERN = re.compile(rf"{KPT_GRADE_PATTERN}\s*(?:→|->)\s*{KPT_GRADE_PATTERN}")
FORMAL_INSTRUCTION_PATTERN = re.compile(
    r"\b(вставьте|заполните|переведите|перепишите|ответьте|напишите|укажите|выберите)\b",
    flags=re.IGNORECASE,
)
FORMAL_TO_INFORMAL_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"\b[Зз]аполните\b", "Заполни"),
    (r"\b[Вв]ставьте\b", "Вставь"),
    (r"\b[Пп]ерепишите\b", "Перепиши"),
    (r"\b[Оо]тветьте\b", "Ответь"),
    (r"\b[Пп]ереведите\b", "Переведи"),
    (r"\b[Нн]апишите\b", "Напиши"),
    (r"\b[Уу]кажите\b", "Укажи"),
    (r"\b[Вв]ыберите\b", "Выбери"),
)
DIALOGUE_TURN_PREFIX = "— "
_SPEAKER_LABEL_PATTERN = re.compile(
    r"^(?:[A-ZÅÄÖŠŽА-ЯЁ][A-Za-zÅÄÖåäöŠŽšžА-Яа-яЁё'’-]{0,24})"
    r"(?: [A-ZÅÄÖŠŽА-ЯЁ][A-Za-zÅÄÖåäöŠŽšžА-Яа-яЁё'’-]{0,24}){0,2}:\s+"
)


def _contains_named_kpt_alternation(
    text: str,
    assessment: ConsonantGradationAssessment | None,
) -> bool:
    """Detect grade notation without mistaking ordinary Finnish dash compounds."""
    if KPT_NAMED_ARROW_PATTERN.search(text) is not None:
        return True
    if assessment is None:
        return False
    for alternation in assessment.alternations:
        for left, right in (
            (alternation.strong_grade, alternation.weak_grade),
            (alternation.weak_grade, alternation.strong_grade),
        ):
            dash_pattern = re.compile(
                rf"(?<![A-Za-zÅÄÖåäöŠŽšž∅]){re.escape(left)}"
                rf"(?:\s+-\s+|\s*[–—]\s*)"
                rf"{re.escape(right)}(?![A-Za-zÅÄÖåäöŠŽšž∅])"
            )
            if dash_pattern.search(text) is not None:
                return True
    return False


def _is_ordered_token_subsequence(phrase_normalized: str, text_normalized: str) -> bool:
    """Check that all tokens of *phrase* appear in *text* in the same order.

    Gaps (e.g. discourse particles inserted between target-phrase tokens) are
    allowed.  Both inputs must already be normalized via ``normalize_answer``.
    """
    phrase_tokens = phrase_normalized.split()
    if not phrase_tokens:
        return True
    text_tokens = text_normalized.split()
    idx = 0
    for token in text_tokens:
        if token == phrase_tokens[idx]:
            idx += 1
            if idx == len(phrase_tokens):
                return True
    return False


def _count_ordered_token_subsequence(phrase_normalized: str, text_normalized: str) -> int:
    """Count non-overlapping ordered-subsequence occurrences of *phrase* in *text*.

    Uses greedy left-to-right matching: each match consumes the matched tokens
    and scanning continues from the next token after the last matched one.
    """
    phrase_tokens = phrase_normalized.split()
    if not phrase_tokens:
        return 0
    text_tokens = text_normalized.split()
    count = 0
    phrase_idx = 0
    for token in text_tokens:
        if token == phrase_tokens[phrase_idx]:
            phrase_idx += 1
            if phrase_idx == len(phrase_tokens):
                count += 1
                phrase_idx = 0
    return count


def normalize_answer(text: str) -> str:
    """Normalize answer text for tolerant matching and checks."""
    cleaned = re.sub(r"[^\w\säöåÄÖÅ-]", " ", text, flags=re.UNICODE)
    return " ".join(cleaned.lower().split())


def count_nonempty_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip())


def has_canonical_dialogue_turns(text: str) -> bool:
    """Return whether every line is one dash-prefixed utterance without a speaker label."""
    lines = text.splitlines()
    if not lines:
        return False
    for line in lines:
        if line != line.rstrip() or not line.startswith(DIALOGUE_TURN_PREFIX):
            return False
        utterance = line.removeprefix(DIALOGUE_TURN_PREFIX)
        if not utterance or utterance != utterance.strip():
            return False
        if _SPEAKER_LABEL_PATTERN.match(utterance) is not None:
            return False
    return True


def count_sentences(text: str) -> int:
    masked = re.sub(r"«[^»]*»", "X", text)
    masked = re.sub(r'"[^"]*"', "X", masked)
    chunks = re.split(r"[.!?]+", masked)
    return sum(1 for chunk in chunks if chunk.strip())


def trim_to_sentences(text: str, max_sentences: int) -> str:
    if max_sentences <= 0:
        return ""
    parts = re.split(r"([.!?]+)", text)
    chunks: list[str] = []
    buffer = ""
    for part in parts:
        if not part:
            continue
        buffer += part
        if re.fullmatch(r"[.!?]+", part):
            sentence = buffer.strip()
            if sentence:
                chunks.append(sentence)
            buffer = ""
            if len(chunks) >= max_sentences:
                break
    if len(chunks) < max_sentences and buffer.strip():
        chunks.append(buffer.strip())
    return " ".join(chunks[:max_sentences]).strip()


def count_blanks(text: str) -> int:
    return len(BLANK_PATTERN.findall(text))


def contains_formal_instruction(text: str) -> bool:
    return bool(FORMAL_INSTRUCTION_PATTERN.search(text))


def normalize_instruction_tone(text: str) -> str:
    normalized = text
    for pattern, replacement in FORMAL_TO_INFORMAL_REPLACEMENTS:
        normalized = re.sub(pattern, replacement, normalized)
    return normalized


def looks_instruction_line(text: str) -> bool:
    normalized = normalize_answer(text)
    return bool(
        re.match(r"^(вставь|заполни|перепиши|ответь|переведи|напиши|укажи|выбери)\b", normalized)
    )


def has_duplicate_instruction_prompt(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    first_norm = normalize_answer(lines[0].rstrip(":"))
    second_norm = normalize_answer(lines[1].rstrip(":"))
    if first_norm and first_norm == second_norm:
        return True
    return looks_instruction_line(lines[0]) and looks_instruction_line(lines[1])


def normalize_exercise_prompt(text: str) -> str:
    lines = [re.sub(r"\s+", " ", line.strip()) for line in text.splitlines() if line.strip()]
    if not lines:
        return ""

    normalized_lines = [normalize_instruction_tone(line) for line in lines]
    if len(normalized_lines) >= 2:
        first = normalized_lines[0]
        second = normalized_lines[1]
        first_norm = normalize_answer(first.rstrip(":"))
        second_norm = normalize_answer(second.rstrip(":"))
        if first_norm and first_norm == second_norm:
            normalized_lines = normalized_lines[1:]
        elif looks_instruction_line(first) and looks_instruction_line(second):
            normalized_lines = normalized_lines[1:]
    return "\n".join(normalized_lines)


def sanitize_hint_text(text: str) -> str:
    cleaned = re.sub(r"(?i)^\s*подсказка\s*:\s*", "", text).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def sanitize_hints(hints: list[str], *, limit: int = 1) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in hints:
        cleaned = sanitize_hint_text(raw)
        if not cleaned:
            continue
        key = normalize_answer(cleaned)
        if not key or key in seen:
            continue
        seen.add(key)
        normalized.append(cleaned)
        if len(normalized) >= limit:
            break
    return normalized


def collect_unit_quality_issues(
    *,
    unit: LearningUnitOutput,
    expected_lemma: str,
    required_form_focus: str,
    required_target_form: str,
    lemma_type: str | None = None,
    part_of_speech: str | None = None,
    lexical_register: str | None = None,
    has_consonant_gradation: bool | None = None,
    consonant_gradation: ConsonantGradationAssessment | None = None,
    mode: str | None = None,
    target_form_register: str | None = None,
) -> list[UnitValidationIssue]:
    issues: list[UnitValidationIssue] = []

    def hard(field: str, code: str, evidence: str) -> None:
        issues.append(
            UnitValidationIssue(
                field=field,
                code=code,
                severity="hard",
                evidence=evidence,
            )
        )

    if expected_lemma and unit.target_lemma != expected_lemma:
        hard(
            "target_lemma",
            "identity_mismatch",
            f"expected exact lemma {expected_lemma!r}, got {unit.target_lemma!r}",
        )

    if not _contains_approved_contextual_form(unit.target_phrase_fi, required_target_form):
        hard(
            "target_phrase_fi",
            "target_missing",
            "target_phrase_fi does not contain the required target form",
        )

    if not _contains_approved_contextual_form(unit.correct_answer, required_target_form):
        hard(
            "correct_answer",
            "answer_scope_mismatch",
            "correct_answer does not contain the required target form",
        )

    dialogue_fi_lines = count_nonempty_lines(unit.dialogue_fi)
    dialogue_ru_lines = count_nonempty_lines(unit.dialogue_ru)
    if dialogue_fi_lines < 2 or dialogue_fi_lines > 3:
        hard("dialogue_fi", "task_shape_mismatch", "dialogue must contain 2-3 turns")
    if dialogue_ru_lines < 2 or dialogue_ru_lines > 3:
        hard("dialogue_ru", "task_shape_mismatch", "translation must contain 2-3 turns")
    if dialogue_fi_lines != dialogue_ru_lines:
        hard(
            "dialogue_ru",
            "translation_mismatch",
            "Finnish and Russian dialogues must have the same turn count",
        )
    if not has_canonical_dialogue_turns(unit.dialogue_fi):
        hard(
            "dialogue_fi",
            "task_shape_mismatch",
            "each Finnish turn must be `— <utterance>` without a speaker name or role label",
        )
    if not has_canonical_dialogue_turns(unit.dialogue_ru):
        hard(
            "dialogue_ru",
            "task_shape_mismatch",
            "each Russian turn must be `— <utterance>` without a speaker name or role label",
        )

    phrase_count = _count_ordered_token_subsequence(
        normalize_answer(unit.target_phrase_fi),
        normalize_answer(unit.dialogue_fi),
    )
    if phrase_count == 0:
        hard("dialogue_fi", "target_missing", "dialogue does not contain target_phrase_fi")
    elif phrase_count > 2:
        hard(
            "dialogue_fi",
            "pragmatic_mismatch",
            "target phrase repeats more than twice in the dialogue",
        )

    if has_duplicate_instruction_prompt(unit.exercise_prompt):
        hard(
            "exercise_prompt",
            "exercise_unanswerable",
            "exercise prompt contains duplicated instruction lines",
        )

    if contains_formal_instruction(unit.exercise_prompt):
        hard(
            "exercise_prompt",
            "language_mismatch",
            "Russian instruction must use informal singular style",
        )

    if unit.exercise_type == "fill_blank":
        if BLANK_PATTERN.search(unit.exercise_prompt) is None:
            hard(
                "exercise_prompt",
                "exercise_unanswerable",
                "fill_blank prompt has no blank placeholder",
            )
        answer_tokens = normalize_answer(unit.correct_answer).split()
        if len(answer_tokens) < 2:
            hard(
                "correct_answer",
                "answer_scope_mismatch",
                "fill_blank correct answer must contain the complete phrase",
            )

    if required_form_focus and unit.form_focus != required_form_focus:
        hard(
            "form_focus",
            "identity_mismatch",
            f"expected exact form focus {required_form_focus!r}, got {unit.form_focus!r}",
        )

    if required_target_form and unit.target_form_fi != required_target_form:
        hard(
            "target_form_fi",
            "identity_mismatch",
            f"expected exact target form {required_target_form!r}, got {unit.target_form_fi!r}",
        )

    _collect_grammar_note_structure_issues(
        unit=unit,
        expected_lemma=expected_lemma,
        lemma_type=lemma_type,
        part_of_speech=part_of_speech,
        lexical_register=lexical_register,
        has_consonant_gradation=has_consonant_gradation,
        consonant_gradation=consonant_gradation,
        mode=mode,
        target_form_register=target_form_register,
        hard=hard,
    )

    heading_fields = {
        "dialogue_fi": (unit.dialogue_fi,),
        "dialogue_ru": (unit.dialogue_ru,),
        "grammar_note_standard": (unit.grammar_note_standard,),
        "grammar_note_advanced": (unit.grammar_note_advanced,),
        "exercise_prompt": (unit.exercise_prompt,),
    }
    for field, values in heading_fields.items():
        if any(_starts_with_phase_heading(value) for value in values if value):
            hard(
                field,
                "heading_leak",
                "provider included a UI/phase heading inside content",
            )

    return issues


def _collect_grammar_note_structure_issues(
    *,
    unit: LearningUnitOutput,
    expected_lemma: str,
    lemma_type: str | None,
    part_of_speech: str | None,
    lexical_register: str | None,
    has_consonant_gradation: bool | None,
    consonant_gradation: ConsonantGradationAssessment | None,
    mode: str | None,
    target_form_register: str | None,
    hard,
) -> None:
    """Enforce only the deterministic labelled-line grammar-note protocol."""
    initial_form_line = f"Начальная форма: {expected_lemma}"
    standard_lines = unit.grammar_note_standard.splitlines()
    advanced_lines = unit.grammar_note_advanced.splitlines()
    canonical_standard_lines = bool(standard_lines) and all(
        line and line == line.strip() for line in standard_lines
    )
    canonical_advanced_lines = bool(advanced_lines) and all(
        line and line == line.strip() for line in advanced_lines
    )

    standard_valid = canonical_standard_lines and standard_lines[0] == initial_form_line
    standard_kpt = [line for line in standard_lines if line.startswith("KPT:")]
    if any(not line.startswith(("Начальная форма:", "KPT:")) for line in standard_lines):
        standard_valid = False
    if len(standard_lines) != len({line.split(":", 1)[0] for line in standard_lines}):
        standard_valid = False
    if has_consonant_gradation is False and standard_kpt:
        standard_valid = False
    if has_consonant_gradation is True:
        if len(standard_kpt) != 1:
            standard_valid = False
        elif (
            standard_kpt[0] != "KPT: есть"
            and KPT_ALTERNATION_PATTERN.fullmatch(standard_kpt[0]) is None
        ):
            standard_valid = False
        elif standard_kpt[0] != "KPT: есть":
            if consonant_gradation is None:
                standard_valid = False
            else:
                allowed_alternations = {
                    rendered
                    for alternation in consonant_gradation.alternations
                    for rendered in (
                        f"KPT: {alternation.strong_grade} → {alternation.weak_grade}",
                        f"KPT: {alternation.weak_grade} → {alternation.strong_grade}",
                    )
                }
                if standard_kpt[0] not in allowed_alternations:
                    standard_valid = False
    if has_consonant_gradation is not True and len(standard_lines) != 1:
        standard_valid = False
    if has_consonant_gradation is True and len(standard_lines) != 2:
        standard_valid = False
    if not standard_valid:
        hard(
            "grammar_note_standard",
            "task_shape_mismatch",
            "standard grammar note does not match the labelled initial-form/KPT template",
        )

    advanced_valid = (
        canonical_advanced_lines
        and len(advanced_lines) >= 2
        and advanced_lines[0] == initial_form_line
    )
    if len(advanced_lines) < 2 or (
        not advanced_lines[1].startswith("Значение: ")
        or not advanced_lines[1][len("Значение: ") :]
    ):
        advanced_valid = False
    advanced_kpt = [line for line in advanced_lines if line.startswith("KPT:")]
    if has_consonant_gradation is not True and advanced_kpt:
        advanced_valid = False
    if has_consonant_gradation is True and advanced_kpt != ["KPT: есть"]:
        advanced_valid = False
    if advanced_kpt and advanced_kpt != ["KPT: есть"]:
        advanced_valid = False
    if _contains_named_kpt_alternation(
        unit.grammar_note_advanced,
        consonant_gradation,
    ):
        advanced_valid = False
    rection_lines = [line for line in advanced_lines if line.startswith("Ректио: ")]
    example_lines = [line for line in advanced_lines if line.startswith("Пример: ")]
    related_lines = [line for line in advanced_lines if line.startswith("Однокоренные слова: ")]
    comparison_lines = [line for line in advanced_lines if line.startswith("Сравнение: ")]
    literary_lines = [line for line in advanced_lines if line.startswith("Литературная форма: ")]
    reserved_labels = (
        "Начальная форма:",
        "Значение:",
        "KPT:",
        "Ректио:",
        "Пример:",
        "Однокоренные слова:",
        "Сравнение:",
        "Литературная форма:",
    )
    if any(
        any(label in line.split(":", 1)[1] for label in reserved_labels)
        for line in advanced_lines
        if ":" in line
    ):
        advanced_valid = False

    expected_labels = ["Начальная форма", "Значение"]
    if advanced_kpt:
        expected_labels.append("KPT")
    if part_of_speech == "verb":
        if len(rection_lines) != len(example_lines) or len(rection_lines) > 1:
            advanced_valid = False
        elif rection_lines:
            expected_labels.extend(("Ректио", "Пример"))
            rection = rection_lines[0].removeprefix("Ректио: ")
            if (
                not rection.startswith(f"{expected_lemma} + ")
                or not rection.removeprefix(f"{expected_lemma} + ").strip()
            ):
                advanced_valid = False
            example = example_lines[0].removeprefix("Пример: ").split(" — ", 1)
            if len(example) != 2 or not all(part.strip() for part in example):
                advanced_valid = False
    elif part_of_speech == "noun":
        if len(related_lines) > 1:
            advanced_valid = False
        elif related_lines:
            expected_labels.append("Однокоренные слова")
            related_payload = related_lines[0].removeprefix("Однокоренные слова: ")
            related = related_payload.split(", ")
            if (
                not 1 <= len(related) <= 4
                or not all(related)
                or len({word.casefold() for word in related}) != len(related)
                or ", ".join(related) != related_payload
                or any(FINNISH_LEXEME_PATTERN.fullmatch(word) is None for word in related)
                or any(word != word.lower() for word in related)
                or expected_lemma.casefold() in {word.casefold() for word in related}
            ):
                advanced_valid = False
    elif part_of_speech == "adjective":
        if len(comparison_lines) != 1:
            advanced_valid = False
        else:
            expected_labels.append("Сравнение")
            comparison = comparison_lines[0].removeprefix("Сравнение: ")
            if lemma_type == "adjective_non_comparable":
                if comparison != "не образуется":
                    advanced_valid = False
            elif comparison == "не образуется":
                if lemma_type == "adjective_comparable":
                    advanced_valid = False
            else:
                forms = [form.strip() for form in comparison.split(";")]
                if len(forms) != 2 or not all(forms) or "; ".join(forms) != comparison:
                    advanced_valid = False

    needs_literary = mode == "real_life" and bool(
        {lexical_register, target_form_register} & {"general_spoken", "informal"}
    )
    if needs_literary != (len(literary_lines) == 1):
        advanced_valid = False
    if not needs_literary and literary_lines:
        advanced_valid = False
    if literary_lines:
        expected_labels.append("Литературная форма")
    labels = [line.split(":", 1)[0] for line in advanced_lines]
    if labels != expected_labels:
        advanced_valid = False
    if not advanced_valid:
        hard(
            "grammar_note_advanced",
            "task_shape_mismatch",
            "advanced grammar note does not match the labelled metadata/POS/register template",
        )


_PHASE_HEADING_PATTERN = re.compile(
    r"^\s*(?:input|noticing|retrieval|feedback|dialogue|диалог|перевод|задание|"
    r"вход|на заметку)\s*(?::|—|-)",
    flags=re.IGNORECASE,
)


def _starts_with_phase_heading(value: str) -> bool:
    first_line = next((line for line in value.splitlines() if line.strip()), "")
    return bool(_PHASE_HEADING_PATTERN.match(first_line))


def _contains_approved_contextual_form(text: str, canonical_form: str) -> bool:
    """Allow exact canonical text or sentence-initial capitalization only."""
    if not canonical_form or not text:
        return False
    escaped = re.escape(canonical_form)
    for match in re.finditer(escaped, text, flags=re.IGNORECASE):
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        if _continues_lexical_token(before) or _continues_lexical_token(after):
            continue
        observed = match.group(0)
        if observed == canonical_form:
            return True
        capitalized = canonical_form[:1].upper() + canonical_form[1:]
        if observed != capitalized:
            continue
        prefix = text[: match.start()].rstrip()
        if not prefix or prefix[-1] in ".!?\n:—-":
            return True
    return False


def _continues_lexical_token(character: str) -> bool:
    return bool(character) and (character.isalnum() or character in {"_", "-", "'"})
