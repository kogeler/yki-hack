from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from yki.core.models import Mode
from yki.llm.eval_harness import (
    PromptEvalSuite,
    apply_candidate_results,
    evaluate_suite,
    grade_case,
    grade_coverage,
    load_eval_suite,
)
from yki.llm.schemas import LexicalPartOfSpeech, LexicalRegister
from yki.tools import prompt_eval

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SUITE_PATH = PROJECT_ROOT / "tests" / "fixtures" / "prompt_evals" / "v5" / "suite.json"
HISTORICAL_SUITE_PATHS = [
    PROJECT_ROOT / "tests" / "fixtures" / "prompt_evals" / version / "suite.json"
    for version in ("v1", "v4")
]


def _reviewed_first_case_payload(*, final_verdict: str = "pass") -> dict[str, object]:
    payload = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    payload["reviewers"] = [
        {
            "reviewer_id": "fi-reviewer-1",
            "reviewer_kind": "human",
            "languages": ["fi", "ru"],
            "qualifications": "Finnish linguist and Russian-speaking evaluator",
            "independent": True,
        },
        {
            "reviewer_id": "fi-reviewer-2",
            "reviewer_kind": "human",
            "languages": ["fi", "ru"],
            "qualifications": "Independent Finnish teacher and bilingual reviewer",
            "independent": True,
        },
    ]
    first = payload["cases"][0]["expectations"]
    required_axes = first["required_expert_axes"]

    def labels(verdict: str) -> list[dict[str, object]]:
        return [
            {
                "axis": axis,
                "verdict": verdict,
                "rationale": f"Evidence-based reviewed verdict for axis {axis}.",
                "source_refs": ["Kotus:test-evidence"] if axis == "finnish_grammar" else [],
            }
            for axis in required_axes
        ]

    first["label_status"] = "reviewed"
    first["expert_reviews"] = [
        {"reviewer_id": "fi-reviewer-1", "labels": labels("pass")},
        {"reviewer_id": "fi-reviewer-2", "labels": labels("pass")},
    ]
    first["expert_labels"] = labels(final_verdict)
    return payload


def test_pilot_suite_covers_dimensions_and_all_cases_conform() -> None:
    suite = load_eval_suite(SUITE_PATH)
    report = evaluate_suite(suite)
    case_ids = [case.id for case in suite.cases]

    assert report.passed is True
    assert case_ids
    assert len(case_ids) == len(set(case_ids))
    assert report.case_count == len(suite.cases)
    assert report.grader_canary_count == sum(case.role == "grader_canary" for case in suite.cases)
    assert report.quality_seed_count == sum(case.role == "quality_seed" for case in suite.cases)
    assert report.grader_canary_count > 0
    assert report.quality_seed_count > 0
    assert report.conforming_case_count == report.case_count
    assert report.coverage.issue_codes == []
    assert len(report.coverage.yki_areas) == 9
    assert report.coverage.cefr_levels == ["A1", "A2", "B1", "B2"]
    assert report.coverage.exercise_types == ["answer", "fill_blank", "rewrite"]
    assert report.coverage.modes == ["real_life", "yki"]
    assert report.quality_seed_coverage.issue_codes == []
    assert report.boundary_coverage.missing_tags
    assert "invariant" in report.boundary_coverage.missing_tags
    assert {case.task_family for case in suite.cases} == {
        "learner_feedback",
        "learning_unit_generation",
        "learning_unit_validation",
        "lemma_forms_generation",
        "lemma_forms_validation",
        "lemma_type_resolution",
        "provider_outcome",
        "topic_seed_generation",
    }
    quality_cases = [case for case in suite.cases if case.role == "quality_seed"]
    quality_coverage = grade_coverage(quality_cases)
    assert quality_coverage == report.quality_seed_coverage
    assert {case.task_family for case in quality_cases} == {
        "learner_feedback",
        "learning_unit_generation",
        "learning_unit_validation",
        "lemma_forms_generation",
        "lemma_forms_validation",
        "lemma_type_resolution",
        "provider_outcome",
        "topic_seed_generation",
    }


def test_canonical_suite_covers_conditional_grammar_note_branches() -> None:
    suite = load_eval_suite(SUITE_PATH)
    cases = {case.id: case for case in suite.cases}
    grades = {grade.case_id: grade for grade in evaluate_suite(suite).cases}
    quality_ids = {
        "unit.pankki.a2.kpt-related-four.accepted",
        "unit.osallistua.b1.verb-rection.accepted",
        "unit.kiva.a2.real-life-comparable-literary.accepted",
        "unit.puinen.a2.non-comparable.accepted",
    }
    canary_ids = {
        "unit.pankki.a2.related-overflow",
        "unit.kiva.a2.real-life-missing-literary",
    }

    assert all(grades[case_id].role == "quality_seed" for case_id in quality_ids)
    assert all(grades[case_id].observed_hard_pass for case_id in quality_ids)
    assert all(grades[case_id].observed_issue_codes == [] for case_id in quality_ids)
    assert all(grades[case_id].fixture_conforms for case_id in quality_ids | canary_ids)
    assert all(
        grades[case_id].observed_issue_codes == ["grammar_note_shape_invalid"]
        for case_id in canary_ids
    )

    pankki = cases["unit.pankki.a2.kpt-related-four.accepted"].candidate_output
    assert pankki["grammar_note_standard"].splitlines() == [
        "Начальная форма: pankki",
        "KPT: kk → k",
    ]
    assert pankki["grammar_note_advanced"].splitlines()[2] == "KPT: есть"
    assert "→" not in pankki["grammar_note_advanced"]
    assert len(pankki["grammar_note_advanced"].split(": ", 3)[-1].split(", ")) == 4

    noun_overflow = cases["unit.pankki.a2.related-overflow"].candidate_output
    assert len(noun_overflow["grammar_note_advanced"].rsplit(": ", 1)[1].split(", ")) == 5

    verb = cases["unit.osallistua.b1.verb-rection.accepted"].candidate_output
    assert "Ректио: osallistua + mihin" in verb["grammar_note_advanced"].splitlines()
    assert any(
        line.startswith("Пример: ") and " — " in line
        for line in verb["grammar_note_advanced"].splitlines()
    )

    comparable = cases["unit.kiva.a2.real-life-comparable-literary.accepted"].candidate_output
    non_comparable = cases["unit.puinen.a2.non-comparable.accepted"].candidate_output
    missing_literary = cases["unit.kiva.a2.real-life-missing-literary"].candidate_output
    assert "Сравнение: kivempi; kivoin" in comparable["grammar_note_advanced"]
    assert "Литературная форма: mukava" in comparable["grammar_note_advanced"]
    assert "Сравнение: не образуется" in non_comparable["grammar_note_advanced"]
    assert "Литературная форма:" not in missing_literary["grammar_note_advanced"]


@pytest.mark.parametrize(
    ("version", "path"),
    list(zip((1, 4), HISTORICAL_SUITE_PATHS, strict=True)),
)
def test_historical_fixture_is_preserved_but_not_silently_adapted(version, path) -> None:
    with pytest.raises(ValueError, match=f"unsupported eval fixture version {version}"):
        load_eval_suite(path)


def test_review_gate_fails_closed_until_semantic_labels_are_reviewed() -> None:
    suite = load_eval_suite(SUITE_PATH)

    pilot = evaluate_suite(suite, require_reviewed=False)
    gate = evaluate_suite(suite, require_reviewed=True)

    assert pilot.passed is True
    assert pilot.review_gate_passed is False
    assert gate.passed is False
    assert gate.review_gate_required is True
    assert gate.pending_human_case_ids == pilot.pending_human_case_ids
    assert gate.pending_human_case_ids


def test_negative_canary_exposes_expected_stable_issue_code() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.koti.a2.writing.wrong_form")

    grade = grade_case(case)

    assert grade.fixture_conforms is True
    assert grade.observed_hard_pass is False
    assert grade.observed_issue_codes == ["target_form_mismatch"]


def _accepted_topic_seed_case():
    suite = load_eval_suite(SUITE_PATH)
    return next(case for case in suite.cases if case.id == "seeds.kauppa.b1.reading.accepted")


def test_topic_seed_grader_requires_exact_prompt_target_count() -> None:
    case = _accepted_topic_seed_case()
    candidate = dict(case.candidate_output)
    candidate["candidates"] = candidate["candidates"][:-1]

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "topic_seed_count" in grade.observed_issue_codes


@pytest.mark.parametrize(
    ("candidate_updates", "expected_code"),
    [
        ({"lemma": "Kauppa"}, "topic_seed_canonical_form"),
        ({"is_proper_name": True}, "topic_seed_proper_name"),
        ({"part_of_speech": "unknown"}, "topic_seed_unknown_pos"),
        ({"lexical_register": "unknown"}, "topic_seed_unknown_register"),
        ({"lexical_register": "general_spoken"}, "topic_seed_register_mismatch"),
        ({"lexical_register": "regional"}, "topic_seed_register_mismatch"),
    ],
)
def test_topic_seed_grader_matches_runtime_candidate_safety_boundary(
    candidate_updates: dict[str, object],
    expected_code: str,
) -> None:
    case = _accepted_topic_seed_case()
    candidate = dict(case.candidate_output)
    candidates = [dict(item) for item in candidate["candidates"]]
    candidates[0].update(candidate_updates)
    candidate["candidates"] = candidates

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert expected_code in grade.observed_issue_codes


def test_topic_seed_grader_rejects_existing_lemma_from_prompt_input() -> None:
    case = _accepted_topic_seed_case()
    assert case.prompt_input is not None
    prompt_input = dict(case.prompt_input)
    prompt_input["existing_lemmas"] = ["KAUPPA"]

    grade = grade_case(case.model_copy(update={"prompt_input": prompt_input}))

    assert "topic_seed_existing_lemma" in grade.observed_issue_codes


def test_topic_seed_grader_allows_spoken_but_not_regional_real_life_register() -> None:
    case = _accepted_topic_seed_case()
    assert case.prompt_input is not None
    prompt_input = dict(case.prompt_input)
    topic = dict(prompt_input["topic"])
    topic["mode"] = "real_life"
    prompt_input["topic"] = topic
    candidate = dict(case.candidate_output)
    candidates = [dict(item) for item in candidate["candidates"]]
    candidates[0]["lexical_register"] = "general_spoken"
    candidate["candidates"] = candidates
    real_life_case = case.model_copy(
        update={"prompt_input": prompt_input, "candidate_output": candidate}
    )

    spoken = grade_case(real_life_case)
    candidates[0]["lexical_register"] = "regional"
    regional = grade_case(real_life_case.model_copy(update={"candidate_output": candidate}))

    assert "topic_seed_register_mismatch" not in spoken.observed_issue_codes
    assert "topic_seed_register_mismatch" in regional.observed_issue_codes


@pytest.mark.parametrize(
    ("candidate_updates", "expected_code"),
    [
        ({"exercise_prompt": "Вставь нужную форму: opiskelija."}, "fill_blank_missing_blank"),
        ({"correct_answer": "Olen"}, "fill_blank_answer_not_phrase"),
    ],
)
def test_fill_blank_failures_keep_distinct_stable_issue_codes(
    candidate_updates: dict[str, object],
    expected_code: str,
) -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.mina.a1.speaking.accepted")
    candidate = dict(case.candidate_output)
    candidate.update(candidate_updates)

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert expected_code in grade.observed_issue_codes
    assert "exercise_instruction_duplicate" not in grade.observed_issue_codes


def test_misaligned_bilingual_turns_use_documented_dialogue_issue_code() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.mina.a1.speaking.accepted")
    candidate = dict(case.candidate_output)
    candidate["dialogue_ru"] = "— Кто ты?"

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "dialogue_shape_invalid" in grade.observed_issue_codes
    assert "unclassified_unit_quality_issue" not in grade.observed_issue_codes


@pytest.mark.parametrize(
    "dialogue_fi",
    [
        "A: Kuka sinä olet?\nB: Olen opiskelija.",
        "Aino: Kuka sinä olet?\nMikko: Olen opiskelija.",
        "— Aino: Kuka sinä olet?\n— Mikko: Olen opiskelija.",
    ],
)
def test_speaker_labels_use_documented_dialogue_issue_code(dialogue_fi: str) -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.mina.a1.speaking.accepted")
    candidate = dict(case.candidate_output)
    candidate["dialogue_fi"] = dialogue_fi

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "dialogue_shape_invalid" in grade.observed_issue_codes
    assert "unclassified_unit_quality_issue" not in grade.observed_issue_codes


def test_invalid_grammar_note_uses_documented_shape_issue_code() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.mina.a1.speaking.accepted")
    candidate = dict(case.candidate_output)
    candidate["grammar_note_advanced"] = f"{candidate['grammar_note_advanced']}\nKPT: kk → k"

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "grammar_note_shape_invalid" in grade.observed_issue_codes
    assert "dialogue_shape_invalid" not in grade.observed_issue_codes


def test_learning_unit_grader_preserves_typed_pos_conditionals() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.mina.a1.speaking.accepted")
    prompt_input = dict(case.prompt_input or {})
    prompt_input["part_of_speech"] = LexicalPartOfSpeech.ADJECTIVE
    prompt_input["lemma_type"] = "adjective_comparable"

    grade = grade_case(case.model_copy(update={"prompt_input": prompt_input}))

    assert "grammar_note_shape_invalid" in grade.observed_issue_codes


def test_learning_unit_grader_preserves_typed_register_and_mode_conditionals() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(case for case in suite.cases if case.id == "unit.mina.a1.speaking.accepted")
    prompt_input = dict(case.prompt_input or {})
    topic = dict(prompt_input["topic"])
    topic["mode"] = Mode.REAL_LIFE
    prompt_input["topic"] = topic
    prompt_input["lexical_register"] = LexicalRegister.GENERAL_SPOKEN

    grade = grade_case(case.model_copy(update={"prompt_input": prompt_input}))

    assert "grammar_note_shape_invalid" in grade.observed_issue_codes


def test_lemma_form_expected_slot_mappings_may_be_signed_subsets() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(
        case for case in suite.cases if case.id == "forms.tyo.b1.writing.accepted-gradation"
    )
    context = dict(case.grader_context)
    context["expected_applicability_by_slot"] = {"gen_sg": "applicable"}
    context["expected_canonical_forms_by_slot"] = {"gen_sg": "pankin"}

    grade = grade_case(case.model_copy(update={"grader_context": context}))

    assert "slot_applicability_mismatch" not in grade.observed_issue_codes
    assert "surface_form_mismatch" not in grade.observed_issue_codes


def test_lemma_type_grader_checks_signed_lemma_but_allows_equivalent_sense_wording() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(
        case for case in suite.cases if case.id == "lemma-type.matkustaminen.a1.speaking.accepted"
    )
    candidate = dict(case.candidate_output)
    candidate.update({"lemma": "muuttaa", "sense_gloss_ru": "переезжать"})

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "lemma_type_lemma_mismatch" in grade.observed_issue_codes
    assert "lemma_type_sense_mismatch" not in grade.observed_issue_codes


def test_lemma_type_grader_checks_signed_resolved_register() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(
        case for case in suite.cases if case.id == "lemma-type.matkustaminen.a1.speaking.accepted"
    )
    candidate = dict(case.candidate_output)
    candidate["lexical_register"] = "informal"

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "lemma_type_register_mismatch" in grade.observed_issue_codes


def test_lemma_form_grader_checks_signed_lemma_identity() -> None:
    suite = load_eval_suite(SUITE_PATH)
    case = next(
        case for case in suite.cases if case.id == "forms.tyo.b1.writing.accepted-gradation"
    )
    candidate = dict(case.candidate_output)
    candidate["lemma"] = "penkki"

    grade = grade_case(case.model_copy(update={"candidate_output": candidate}))

    assert "lemma_form_lemma_mismatch" in grade.observed_issue_codes


def test_fixture_schema_rejects_unknown_fields() -> None:
    payload = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    payload["cases"][0]["unexpected_policy"] = "must not be ignored"

    with pytest.raises(ValidationError, match="unexpected_policy"):
        PromptEvalSuite.model_validate(payload)


def test_fixture_schema_rejects_unknown_prompt_input_fields() -> None:
    payload = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    payload["cases"][0]["prompt_input"]["target_form_typo"] = "olen"

    with pytest.raises(ValidationError, match="target_form_typo"):
        PromptEvalSuite.model_validate(payload)


def test_pending_semantic_case_must_name_review_axes() -> None:
    payload = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    payload["cases"][0]["expectations"]["required_expert_axes"] = []

    with pytest.raises(ValidationError, match="pending cases must name required expert axes"):
        PromptEvalSuite.model_validate(payload)


def test_pending_semantic_cases_have_source_backed_pre_review() -> None:
    suite = load_eval_suite(SUITE_PATH)
    pending = [
        case for case in suite.cases if case.expectations.label_status == "pending_human_review"
    ]

    assert pending
    assert all(case.source_refs for case in pending)


def test_case_source_references_must_be_absolute_https_urls() -> None:
    payload = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    payload["cases"][0]["source_refs"] = ["Kotus:unresolvable"]

    with pytest.raises(ValidationError, match="absolute https URLs"):
        PromptEvalSuite.model_validate(payload)


def test_reviewed_case_preserves_two_independent_reviews_and_adjudication() -> None:
    suite = PromptEvalSuite.model_validate(_reviewed_first_case_payload())
    reviewed = suite.cases[0].expectations

    assert reviewed.label_status == "reviewed"
    assert len(reviewed.expert_reviews) == 2
    assert {label.axis for label in reviewed.expert_labels} == set(reviewed.required_expert_axes)


def test_reviewed_case_requires_two_reviewers_for_every_axis() -> None:
    payload = _reviewed_first_case_payload()
    payload["cases"][0]["expectations"]["expert_reviews"][1]["labels"].pop()

    with pytest.raises(ValidationError, match="requires two reviewer labels"):
        PromptEvalSuite.model_validate(payload)


def test_reviewer_must_be_registered_and_language_qualified() -> None:
    payload = _reviewed_first_case_payload()
    payload["cases"][0]["expectations"]["expert_reviews"][0]["reviewer_id"] = "unknown"

    with pytest.raises(ValidationError, match="references unknown reviewer"):
        PromptEvalSuite.model_validate(payload)

    payload = _reviewed_first_case_payload()
    payload["reviewers"][0]["languages"] = ["fi"]
    with pytest.raises(ValidationError, match="must declare Russian"):
        PromptEvalSuite.model_validate(payload)


def test_review_gate_rejects_uncertain_adjudicated_label_and_reports_agreement() -> None:
    payload = _reviewed_first_case_payload(final_verdict="uncertain")
    suite = PromptEvalSuite.model_validate(payload)
    report = evaluate_suite(suite, require_reviewed=True)

    assert report.review_gate_passed is False
    assert report.nonpassing_expert_case_ids == ["unit.mina.a1.speaking.accepted"]
    assert report.reviewer_count == 2
    assert report.reviewer_agreement[0].agreement_rate == 1.0


def test_candidate_result_replacement_requires_exact_case_identity() -> None:
    suite = load_eval_suite(SUITE_PATH)
    outputs = {
        case.id: case.candidate_output for case in suite.cases if case.role == "quality_seed"
    }

    replaced = apply_candidate_results(suite, outputs)
    assert replaced == suite

    outputs.pop(next(iter(outputs)))
    with pytest.raises(ValueError, match="candidate result ids differ"):
        apply_candidate_results(suite, outputs)


def test_quality_prompt_inputs_are_complete_and_do_not_expose_oracle_keys() -> None:
    suite = load_eval_suite(SUITE_PATH)
    quality_cases = [case for case in suite.cases if case.role == "quality_seed"]

    assert quality_cases
    for case in quality_cases:
        assert case.prompt_input
        assert not any(key.startswith("expected_") for key in case.prompt_input)


def test_replaced_bad_quality_output_fails_without_mutating_canaries() -> None:
    suite = load_eval_suite(SUITE_PATH)
    outputs = {
        case.id: case.candidate_output for case in suite.cases if case.role == "quality_seed"
    }
    broken_id = "unit.mina.a1.speaking.accepted"
    outputs[broken_id] = dict(outputs[broken_id]) | {"target_form_fi": "olet"}

    report = evaluate_suite(apply_candidate_results(suite, outputs))
    broken = next(grade for grade in report.cases if grade.case_id == broken_id)

    assert report.passed is False
    assert broken.fixture_conforms is False
    assert broken.observed_issue_codes == ["target_form_mismatch"]
    assert all(grade.fixture_conforms for grade in report.cases if grade.role == "grader_canary")


def test_prompt_eval_cli_reports_pilot_and_review_gate(capsys) -> None:
    assert prompt_eval.main(["--suite", str(SUITE_PATH)]) == 0
    pilot = json.loads(capsys.readouterr().out)
    assert pilot["passed"] is True
    assert pilot["review_gate_passed"] is False

    assert prompt_eval.main(["--suite", str(SUITE_PATH), "--require-reviewed"]) == 1
    gate = json.loads(capsys.readouterr().out)
    assert gate["passed"] is False
    assert gate["review_gate_required"] is True


def test_prompt_eval_modules_have_no_provider_client_imports() -> None:
    forbidden_prefixes = (
        "google",
        "openai",
        "yki.llm.client",
        "yki.llm.codex_client",
        "yki.korp",
    )
    for relative_path in (
        "src/yki/llm/eval_harness.py",
        "src/yki/tools/prompt_eval.py",
    ):
        tree = ast.parse((PROJECT_ROOT / relative_path).read_text(encoding="utf-8"))
        imports: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append(node.module or "")
        assert not any(
            imported.startswith(prefix) for imported in imports for prefix in forbidden_prefixes
        )
