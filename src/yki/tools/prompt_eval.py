"""Run the repository-local prompt-evaluation harness without provider calls."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from yki.llm.eval_harness import apply_candidate_results, evaluate_suite, load_eval_suite

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SUITE = PROJECT_ROOT / "tests" / "fixtures" / "prompt_evals" / "v5" / "suite.json"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Grade supplied prompt-eval fixtures offline. This command has no LLM client "
            "and cannot call Codex, OpenAI, Google, Vertex, or Korp."
        )
    )
    parser.add_argument("--suite", type=Path, default=DEFAULT_SUITE)
    parser.add_argument(
        "--candidate-results",
        type=Path,
        help=(
            "Optional JSON object mapping every quality_seed case id to an externally "
            "generated output; grader canaries are never replaced."
        ),
    )
    parser.add_argument(
        "--require-reviewed",
        action="store_true",
        help="Fail while any semantic case still awaits qualified human review.",
    )
    return parser


def _load_candidate_results(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid candidate-results JSON at {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("candidate-results JSON must be an object keyed by eval case id")
    return payload


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    suite = load_eval_suite(args.suite)
    if args.candidate_results is not None:
        suite = apply_candidate_results(suite, _load_candidate_results(args.candidate_results))
    report = evaluate_suite(suite, require_reviewed=args.require_reviewed)
    print(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report.passed else 1


if __name__ == "__main__":  # pragma: no cover - exercised through the module command
    raise SystemExit(main())
