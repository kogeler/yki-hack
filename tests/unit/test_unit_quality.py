"""Tests for unit_quality helpers and quality gate behaviour."""

from __future__ import annotations

import pytest

from tests.llm_support import make_gradation_assessment
from yki.core.unit_quality import (
    _count_ordered_token_subsequence,
    _is_ordered_token_subsequence,
    collect_unit_quality_issues,
    normalize_answer,
)
from yki.llm.schemas import GradationAlternation, LearningUnitOutput


def test_answer_normalization_ignores_letter_case_and_harmless_punctuation() -> None:
    assert normalize_answer("PUHUN VÄHÄN!") == normalize_answer("Puhun vähän.")
    assert normalize_answer("puhun vähän") != normalize_answer("puhun vahan")


# ---------------------------------------------------------------------------
# _is_ordered_token_subsequence
# ---------------------------------------------------------------------------


class TestIsOrderedTokenSubsequence:
    def test_exact_match(self):
        assert _is_ordered_token_subsequence("mistä te juttelette", "mistä te juttelette")

    def test_single_particle_insertion(self):
        assert _is_ordered_token_subsequence("mistä te juttelette", "mistä te oikein juttelette")

    def test_multiple_particle_insertions(self):
        assert _is_ordered_token_subsequence(
            "mistä te juttelette", "mistä te nyt oikein juttelette"
        )

    def test_prefix_tokens_allowed(self):
        assert _is_ordered_token_subsequence("pitää lähteä", "minun pitää nyt lähteä")

    def test_missing_token(self):
        assert not _is_ordered_token_subsequence("mistä te juttelette", "mistä te oikein")

    def test_wrong_order(self):
        assert not _is_ordered_token_subsequence("mistä te juttelette", "juttelette te mistä")

    def test_single_token(self):
        assert _is_ordered_token_subsequence("juttelette", "te oikein juttelette")

    def test_empty_phrase(self):
        assert _is_ordered_token_subsequence("", "anything goes here")

    def test_phrase_longer_than_text(self):
        assert not _is_ordered_token_subsequence("a b c d", "a b")

    def test_kenen_kanssa_with_oikein(self):
        assert _is_ordered_token_subsequence(
            "kenen kanssa sä juttelet",
            "kenen kanssa sä oikein juttelet",
        )

    def test_analytic_form_with_insertion(self):
        assert _is_ordered_token_subsequence("en juttele", "mä en kyllä juttele")

    def test_duplicate_tokens_in_phrase(self):
        # Phrase "ei ei juttele" requires two "ei" in order
        assert _is_ordered_token_subsequence("ei ei juttele", "ei ei juttele")
        assert not _is_ordered_token_subsequence("ei ei juttele", "ei juttele")


# ---------------------------------------------------------------------------
# _count_ordered_token_subsequence
# ---------------------------------------------------------------------------


class TestCountOrderedTokenSubsequence:
    def test_single_occurrence(self):
        assert (
            _count_ordered_token_subsequence("mistä te juttelette", "hei mistä te juttelette") == 1
        )

    def test_two_occurrences_across_turns(self):
        dialogue = normalize_answer(
            "— Mistä te juttelette?\n— Me juttelette ihan vain. Mistä te juttelette?"
        )
        phrase = normalize_answer("Mistä te juttelette")
        assert _count_ordered_token_subsequence(phrase, dialogue) == 2

    def test_occurrence_with_particle(self):
        assert (
            _count_ordered_token_subsequence("mistä te juttelette", "mistä te oikein juttelette")
            == 1
        )

    def test_three_occurrences(self):
        text = "a b a b a b"
        assert _count_ordered_token_subsequence("a b", text) == 3

    def test_empty_phrase(self):
        assert _count_ordered_token_subsequence("", "a b c") == 0

    def test_no_match(self):
        assert _count_ordered_token_subsequence("x y z", "a b c") == 0


# ---------------------------------------------------------------------------
# collect_unit_quality_issues — target phrase in dialogue
# ---------------------------------------------------------------------------


def _make_unit(**overrides: object) -> LearningUnitOutput:
    dialogue_fi = str(
        overrides.pop(
            "dialogue_fi",
            "— Mistä te oikein juttelette?\n— Ihan vain viikonlopusta.",
        )
    )
    dialogue_ru = str(
        overrides.pop(
            "dialogue_ru",
            "— О чём вы тут болтаете?\n— Просто о выходных.",
        )
    )
    exercise_prompt = str(
        overrides.pop("exercise_prompt", "Напиши фразу, вставив слово: Mistä te ___?")
    )
    correct_answer = str(overrides.pop("correct_answer", "Mistä te juttelette?"))
    defaults: dict[str, object] = {
        "dialogue_fi": dialogue_fi,
        "dialogue_ru": dialogue_ru,
        "target_lemma": "jutella",
        "target_form_fi": "juttelette",
        "form_focus": "ind_pres_act_aff_2pl",
        "target_phrase_fi": "mistä te juttelette",
        "target_phrase_ru": "о чём вы болтаете",
        "grammar_note_standard": "Начальная форма: jutella",
        "grammar_note_advanced": "Начальная форма: jutella\nЗначение: болтать",
        "exercise_type": "fill_blank",
        "exercise_prompt": exercise_prompt,
        "correct_answer": correct_answer,
        "hints": ["2-е лицо мн. числа от jutella"],
    }
    defaults.update(overrides)
    return LearningUnitOutput.model_validate(defaults)


def _issues(unit: LearningUnitOutput):
    return collect_unit_quality_issues(
        unit=unit,
        expected_lemma="jutella",
        required_form_focus="ind_pres_act_aff_2pl",
        required_target_form="juttelette",
    )


class TestCollectUnitQualityIssuesTargetPhrase:
    def test_exact_phrase_match_passes(self):
        unit = _make_unit(
            dialogue_fi="— Mistä te juttelette?\n— Ihan vain viikonlopusta.",
            target_phrase_fi="Mistä te juttelette",
        )
        issues = _issues(unit)
        assert not any(issue.code == "target_missing" for issue in issues)

    def test_phrase_with_discourse_particle_passes(self):
        unit = _make_unit(
            dialogue_fi="— Mistä te oikein juttelette?\n— Ihan vain viikonlopusta.",
            target_phrase_fi="mistä te juttelette",
        )
        issues = _issues(unit)
        assert not any(issue.code == "target_missing" for issue in issues)

    def test_missing_phrase_rejected(self):
        unit = _make_unit(
            dialogue_fi="— Mitä kuuluu?\n— Ihan hyvää.",
            target_phrase_fi="mistä te juttelette",
        )
        issues = _issues(unit)
        assert any(
            issue.code == "target_missing" and issue.field == "dialogue_fi" for issue in issues
        )

    def test_phrase_repeated_three_times_rejected(self):
        unit = _make_unit(
            dialogue_fi=(
                "— Mistä te juttelette? Mistä te juttelette?\n— Mistä te juttelette, ihan vain."
            ),
            dialogue_ru="— Повтор.\n— Повтор.",
            target_phrase_fi="mistä te juttelette",
        )
        issues = _issues(unit)
        assert any("repeats more than twice" in issue.evidence for issue in issues)

    def test_phrase_repeated_twice_with_particles_ok(self):
        unit = _make_unit(
            dialogue_fi=(
                "— Mistä te oikein juttelette?\n— Mistä te juttelette, ihan vain viikonlopusta."
            ),
            dialogue_ru="— О чём?\n— О выходных.",
            target_phrase_fi="mistä te juttelette",
        )
        issues = _issues(unit)
        assert not any("repeats more than twice" in issue.evidence for issue in issues)


class TestDialogueTurnProtocol:
    def test_dash_prefixed_utterances_are_accepted(self) -> None:
        issues = _issues(_make_unit())

        assert not any(
            issue.code == "task_shape_mismatch" and issue.field in {"dialogue_fi", "dialogue_ru"}
            for issue in issues
        )

    @pytest.mark.parametrize(
        ("field", "dialogue"),
        [
            ("dialogue_fi", "A: Mistä te juttelette?\nB: Viikonlopusta."),
            ("dialogue_fi", "Aino: Mistä te juttelette?\nMikko: Viikonlopusta."),
            ("dialogue_fi", "— Aino: Mistä te juttelette?\n— Mikko: Viikonlopusta."),
            ("dialogue_ru", "Учитель: О чём вы говорите?\nУченик: О выходных."),
            ("dialogue_ru", "— Учитель: О чём вы говорите?\n— Ученик: О выходных."),
            ("dialogue_fi", "- Mistä te juttelette?\n- Viikonlopusta."),
            ("dialogue_fi", "—Mistä te juttelette?\n—Viikonlopusta."),
        ],
    )
    def test_speaker_labels_and_noncanonical_markers_are_rejected(
        self,
        field: str,
        dialogue: str,
    ) -> None:
        issues = _issues(_make_unit(**{field: dialogue}))

        assert any(
            issue.code == "task_shape_mismatch" and issue.field == field for issue in issues
        )

    def test_contextual_sentence_initial_capitalization_is_allowed(self):
        unit = _make_unit(
            target_form_fi="mistä",
            target_lemma="mikä",
            form_focus="elative_sg",
            target_phrase_fi="mistä te juttelette",
            correct_answer="Mistä te juttelette?",
        )
        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="mikä",
            required_form_focus="elative_sg",
            required_target_form="mistä",
        )
        assert not any(
            issue.field in {"target_phrase_fi", "correct_answer"}
            and issue.code in {"target_missing", "answer_scope_mismatch"}
            for issue in issues
        )

    def test_target_form_substring_inside_longer_word_is_rejected(self):
        unit = _make_unit(
            target_lemma="tehdä",
            target_form_fi="tee",
            form_focus="imp_act_aff_2sg",
            dialogue_fi="— Teen työtä.\n— Hyvä.",
            target_phrase_fi="Teen työtä",
            correct_answer="Teen työtä.",
        )
        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="tehdä",
            required_form_focus="imp_act_aff_2sg",
            required_target_form="tee",
        )
        assert any(
            issue.field == "target_phrase_fi" and issue.code == "target_missing"
            for issue in issues
        )

    def test_target_phrase_must_itself_contain_required_form(self):
        unit = _make_unit(target_phrase_fi="ihan vain viikonlopusta")

        issues = _issues(unit)

        assert any(
            issue.field == "target_phrase_fi" and issue.code == "target_missing"
            for issue in issues
        )

    def test_correct_answer_must_itself_practise_required_form(self):
        unit = _make_unit(correct_answer="Mistä te puhutte?")

        issues = _issues(unit)

        assert any(
            issue.field == "correct_answer" and issue.code == "answer_scope_mismatch"
            for issue in issues
        )

    def test_phase_heading_is_a_hard_issue(self):
        unit = _make_unit(
            dialogue_fi="INPUT: — Mistä te juttelette?\n— Viikonlopusta.",
        )
        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
        )
        assert any(issue.code == "heading_leak" for issue in issues)


class TestGrammarNoteStructure:
    def test_old_technical_lemma_label_is_rejected(self) -> None:
        unit = _make_unit(
            grammar_note_standard="Лемма: jutella",
            grammar_note_advanced="Лемма: jutella\nЗначение: болтать",
        )

        issues = _issues(unit)

        assert {issue.field for issue in issues if issue.code == "task_shape_mismatch"} >= {
            "grammar_note_standard",
            "grammar_note_advanced",
        }

    @pytest.mark.parametrize(
        ("standard_note", "advanced_note"),
        [
            (
                "Начальная форма: jutella\nФорма: juttelette",
                "Начальная форма: jutella\nЗначение: болтать",
            ),
            (
                "Начальная форма: jutella\nСогласование: форма согласуется",
                "Начальная форма: jutella\nЗначение: болтать",
            ),
            (
                "Начальная форма: jutella",
                "Начальная форма: jutella\nЗначение: болтать\nФорма: juttelette",
            ),
        ],
    )
    def test_closed_templates_reject_live_discovered_metadata_lines(
        self,
        standard_note,
        advanced_note,
    ):
        unit = _make_unit(
            grammar_note_standard=standard_note,
            grammar_note_advanced=advanced_note,
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field.startswith("grammar_note_") for issue in issues)

    def test_kpt_indicator_fails_closed_without_signed_gradation_flag(self):
        unit = _make_unit(
            grammar_note_advanced="Начальная форма: jutella\nЗначение: болтать\nKPT: есть",
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    def test_truncated_advanced_note_is_rejected_without_crashing(self):
        unit = _make_unit(grammar_note_advanced="Начальная форма: jutella")

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    def test_verb_templates_accept_kpt_rection_and_example(self):
        unit = _make_unit(
            grammar_note_standard="Начальная форма: jutella\nKPT: t → tt",
            grammar_note_advanced=(
                "Начальная форма: jutella\n"
                "Значение: болтать\n"
                "KPT: есть\n"
                "Ректио: jutella + mistä\n"
                "Пример: Juttelemme matkasta. — Мы разговариваем о поездке."
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=True,
            consonant_gradation=make_gradation_assessment("present").model_copy(
                update={
                    "alternations": [
                        GradationAlternation(
                            strong_grade="tt",
                            weak_grade="t",
                            strong_example_fi="juttelette",
                            weak_example_fi="jutella",
                        )
                    ]
                }
            ),
            mode="yki",
            target_form_register="standard",
        )

        assert not any(issue.field.startswith("grammar_note_") for issue in issues)

    def test_named_standard_kpt_fails_closed_without_authoritative_assessment(self):
        unit = _make_unit(
            grammar_note_standard="Начальная форма: jutella\nKPT: zz → z",
            grammar_note_advanced="Начальная форма: jutella\nЗначение: болтать\nKPT: есть",
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=True,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_standard" for issue in issues)

    def test_advanced_kpt_must_not_name_concrete_alternation(self):
        unit = _make_unit(
            grammar_note_standard="Начальная форма: jutella\nKPT: tt → t",
            grammar_note_advanced="Начальная форма: jutella\nЗначение: болтать\nKPT: tt → t",
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=True,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    @pytest.mark.parametrize(
        "advanced_note",
        [
            "Начальная форма: jutella\nЗначение: болтать (t → tt)\nKPT: есть",
            "Начальная форма: jutella\nЗначение: болтать (kk - k)\nKPT: есть",
            "Начальная форма: jutella\nЗначение: болтать (kk -> k)\nKPT: есть",
            "Начальная форма: jutella\nЗначение: болтать; Ректио: jutella + mistä\nKPT: есть",
        ],
    )
    def test_advanced_note_cannot_hide_alternation_or_label_inside_a_value(
        self,
        advanced_note,
    ):
        unit = _make_unit(
            grammar_note_standard="Начальная форма: jutella\nKPT: есть",
            grammar_note_advanced=advanced_note,
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=True,
            consonant_gradation=make_gradation_assessment("present"),
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    def test_advanced_note_allows_an_ordinary_finnish_dash_compound(self):
        unit = _make_unit(
            grammar_note_standard="Начальная форма: jutella\nKPT: есть",
            grammar_note_advanced=(
                "Начальная форма: jutella\n"
                "Значение: болтать\n"
                "KPT: есть\n"
                "Ректио: jutella + mistä\n"
                "Пример: Juttelen Helsinki–Turku-reitistä. — "
                "Я говорю о маршруте Хельсинки — Турку."
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=True,
            consonant_gradation=make_gradation_assessment("present"),
            mode="yki",
            target_form_register="standard",
        )

        assert not any(issue.field == "grammar_note_advanced" for issue in issues)

    def test_standard_kpt_must_use_an_authoritative_gradation_pair(self):
        unit = _make_unit(
            grammar_note_standard="Начальная форма: jutella\nKPT: tt → t",
            grammar_note_advanced="Начальная форма: jutella\nЗначение: болтать\nKPT: есть",
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=True,
            consonant_gradation=make_gradation_assessment("present"),
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_standard" for issue in issues)

    def test_spoken_real_life_note_requires_literary_form(self):
        unit = _make_unit()

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="general_spoken",
            has_consonant_gradation=False,
            mode="real_life",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    @pytest.mark.parametrize("related_count", [0, 1, 4])
    def test_noun_accepts_up_to_four_available_same_root_words(self, related_count):
        related = ""
        if related_count:
            candidates = ("juttelu", "jutustelu", "jutteleminen", "jututtaminen")
            words = ", ".join(candidates[:related_count])
            related = f"\nОднокоренные слова: {words}"
        unit = _make_unit(
            grammar_note_advanced=f"Начальная форма: jutella\nЗначение: болтовня{related}",
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="noun",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert not any(issue.field == "grammar_note_advanced" for issue in issues)

    def test_noun_rejects_more_than_four_same_root_words(self):
        unit = _make_unit(
            grammar_note_advanced=(
                "Начальная форма: jutella\n"
                "Значение: болтовня\n"
                "Однокоренные слова: sana1, sana2, sana3, sana4, sana5"
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="noun",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    @pytest.mark.parametrize(
        "related_payload",
        [
            "talo; talollinen; taloton; taloyhtiö; talonmies",
            "talo talollinen taloton taloyhtiö talonmies",
            "talo,talollinen",
            "talo, , talollinen",
            "talo, TALO",
            "talo, kaksi sanaa",
            "jutella",
        ],
    )
    def test_noun_rejects_noncanonical_or_nonlexical_related_items(self, related_payload):
        unit = _make_unit(
            grammar_note_advanced=(
                f"Начальная форма: jutella\nЗначение: болтовня\nОднокоренные слова: {related_payload}"
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="noun",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    @pytest.mark.parametrize(
        "standard_note",
        [
            "Начальная форма: jutella\nKPT:tt → t",
            "Начальная форма: jutella\nKPT:: → :",
            "Начальная форма: jutella\n\nKPT: tt → t",
            "Начальная форма: jutella\n KPT: tt → t",
        ],
    )
    def test_standard_kpt_requires_canonical_lines(self, standard_note):
        unit = _make_unit(grammar_note_standard=standard_note)

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            has_consonant_gradation=True,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_standard" for issue in issues)

    def test_spoken_target_form_requires_literary_form_for_standard_lexeme(self):
        unit = _make_unit()

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            part_of_speech="verb",
            lexical_register="standard",
            has_consonant_gradation=False,
            mode="real_life",
            target_form_register="general_spoken",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    @pytest.mark.parametrize(
        ("lemma_type", "comparison"),
        [
            ("adjective_comparable", "jutellampi; jutellain"),
            ("adjective_non_comparable", "не образуется"),
        ],
    )
    def test_adjective_template_matches_comparability(self, lemma_type, comparison):
        unit = _make_unit(
            grammar_note_advanced=(
                f"Начальная форма: jutella\nЗначение: тест\nСравнение: {comparison}"
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            lemma_type=lemma_type,
            part_of_speech="adjective",
            lexical_register="standard",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert not any(issue.field == "grammar_note_advanced" for issue in issues)

    def test_comparable_adjective_cannot_claim_comparison_is_absent(self):
        unit = _make_unit(
            grammar_note_advanced=(
                "Начальная форма: jutella\nЗначение: тест\nСравнение: не образуется"
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            lemma_type="adjective_comparable",
            part_of_speech="adjective",
            lexical_register="standard",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)

    @pytest.mark.parametrize(
        "comparison",
        ["jutellampi;jutellain", "jutellampi ;   jutellain"],
    )
    def test_adjective_comparison_requires_canonical_separator(self, comparison):
        unit = _make_unit(
            grammar_note_advanced=(
                f"Начальная форма: jutella\nЗначение: тест\nСравнение: {comparison}"
            ),
        )

        issues = collect_unit_quality_issues(
            unit=unit,
            expected_lemma="jutella",
            required_form_focus="ind_pres_act_aff_2pl",
            required_target_form="juttelette",
            lemma_type="adjective_comparable",
            part_of_speech="adjective",
            lexical_register="standard",
            has_consonant_gradation=False,
            mode="yki",
            target_form_register="standard",
        )

        assert any(issue.field == "grammar_note_advanced" for issue in issues)
