#!/usr/bin/env python3
"""Inspect Vertex model metadata and probe OpenAI-compatible model ids."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from openai import OpenAI

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
PUBLISHER_MODELS_URL = "https://aiplatform.googleapis.com/v1beta1/publishers/google/models"
DEFAULT_KEY_PATH = Path(__file__).resolve().parents[1] / "google-service-account.json"
VERTEX_OPENAPI_URL_TEMPLATE = (
    "https://aiplatform.googleapis.com/v1/projects/{project_id}/locations/{location}/"
    "endpoints/openapi"
)


@dataclass(frozen=True)
class PublisherModel:
    """Model metadata returned by the Vertex publisher-model catalog."""

    name: str
    model_id: str
    openapi_model_id: str
    version_id: str
    launch_stage: str


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Inspect the raw Vertex publisher-model catalog and probe exact "
            "OpenAI-compatible model ids against /endpoints/openapi."
        )
    )
    parser.add_argument(
        "--contains",
        default="",
        help=(
            "Optional case-insensitive substring filter for raw publisher-model names "
            "or OpenAI-compatible ids, e.g. 'gemini', '3.1', or 'pro'."
        ),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help=(
            "Optional case-insensitive exclusion substring for names/model ids. Can be repeated."
        ),
    )
    parser.add_argument(
        "--family",
        default="",
        help="Optional publisher model id prefix filter, e.g. 'gemini-3'.",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=200,
        help="Page size for the Vertex models API.",
    )
    parser.add_argument(
        "--describe",
        default="",
        help="Describe a specific publisher model id, e.g. 'gemini-3.1-pro-preview'.",
    )
    parser.add_argument(
        "--probe-openapi",
        default="",
        help=(
            "Probe a model through the Vertex OpenAI-compatible endpoint, e.g. "
            "'google/gemini-3.1-pro-preview'."
        ),
    )
    parser.add_argument(
        "--probe-matches",
        action="store_true",
        help=(
            "Probe all publisher-model catalog entries selected by the filters "
            "through /endpoints/openapi."
        ),
    )
    parser.add_argument(
        "--ga-only",
        action="store_true",
        help="Only include publisher catalog models whose launch stage is GA.",
    )
    parser.add_argument(
        "--location",
        default="global",
        help="Vertex location for the OpenAI-compatible probe. Default: global.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=128,
        help="max_tokens for the OpenAI-compatible probe. Default: 128.",
    )
    return parser.parse_args()


def _load_access_token(key_path: Path) -> str:
    credentials = service_account.Credentials.from_service_account_file(
        str(key_path),
        scopes=[SCOPE],
    )
    credentials.refresh(Request())
    if not credentials.token:
        raise RuntimeError("Google credentials refresh succeeded but token is empty")
    return credentials.token


def _load_project_id(key_path: Path) -> str:
    payload = json.loads(key_path.read_text())
    project_id = str(payload.get("project_id", "")).strip()
    if not project_id:
        raise RuntimeError(f"project_id is missing in service-account file: {key_path}")
    return project_id


def _iter_models(*, access_token: str, page_size: int) -> list[dict]:
    page_token: str | None = None
    models: list[dict] = []

    while True:
        params = {"pageSize": str(page_size)}
        if page_token:
            params["pageToken"] = page_token
        response = requests.get(
            PUBLISHER_MODELS_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        models.extend(payload.get("publisherModels", []))
        page_token = payload.get("nextPageToken")
        if not page_token:
            return models


def _describe_model(*, access_token: str, model_id: str) -> dict:
    response = requests.get(
        f"{PUBLISHER_MODELS_URL}/{model_id}",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def _publisher_model_id_from_name(name: str) -> str:
    return name.rsplit("/", maxsplit=1)[-1].strip()


def _normalize_publisher_model_id(value: str) -> str:
    normalized = value.strip()
    if normalized.startswith("google/"):
        normalized = normalized[len("google/") :]
    if "/" in normalized:
        normalized = _publisher_model_id_from_name(normalized)
    return normalized


def _normalize_openapi_model_id(value: str) -> str:
    normalized = value.strip()
    if normalized.startswith("publishers/"):
        normalized = _publisher_model_id_from_name(normalized)
    if not normalized.startswith("google/"):
        normalized = f"google/{normalized}"
    return normalized


def _catalog_model_from_payload(payload: dict) -> PublisherModel | None:
    name = str(payload.get("name", "")).strip()
    if not name:
        return None
    model_id = _publisher_model_id_from_name(name)
    if not model_id:
        return None
    return PublisherModel(
        name=name,
        model_id=model_id,
        openapi_model_id=f"google/{model_id}",
        version_id=str(payload.get("versionId", "")).strip() or "-",
        launch_stage=str(payload.get("launchStage", "")).strip() or "-",
    )


def _probe_openapi_model(
    *,
    access_token: str,
    project_id: str,
    location: str,
    model: str,
    max_tokens: int,
) -> dict:
    client = OpenAI(
        api_key=access_token,
        base_url=VERTEX_OPENAPI_URL_TEMPLATE.format(
            project_id=project_id,
            location=location,
        ),
    )
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": "Reply with exactly OK"}],
        max_tokens=max_tokens,
    )
    return response.model_dump()


def _normalize_filter(value: str) -> str:
    return value.strip().lower()


def _normalize_excludes(values: list[str]) -> tuple[str, ...]:
    return tuple(normalized for value in values if (normalized := _normalize_filter(value)))


def _matches_filters(*, value: str, contains: str, excludes: tuple[str, ...]) -> bool:
    normalized = value.lower()
    if contains and contains not in normalized:
        return False
    if any(exclude in normalized for exclude in excludes):
        return False
    return True


def _matches_model_filters(
    *,
    model: PublisherModel,
    family: str,
    contains: str,
    excludes: tuple[str, ...],
    ga_only: bool,
) -> bool:
    if family and not model.model_id.lower().startswith(family):
        return False
    if ga_only and model.launch_stage.upper() != "GA":
        return False
    searchable = f"{model.name} {model.openapi_model_id}"
    return _matches_filters(value=searchable, contains=contains, excludes=excludes)


def _select_catalog_models(
    *,
    raw_models: list[dict],
    family: str,
    contains: str,
    excludes: tuple[str, ...],
    ga_only: bool,
) -> list[PublisherModel]:
    selected: list[PublisherModel] = []
    for raw_model in raw_models:
        model = _catalog_model_from_payload(raw_model)
        if model is None:
            continue
        if not _matches_model_filters(
            model=model,
            family=family,
            contains=contains,
            excludes=excludes,
            ga_only=ga_only,
        ):
            continue
        selected.append(model)
    return selected


def _probe_summary(payload: dict) -> dict[str, str]:
    finish_reason = "-"
    content_present = "no"
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first_choice = choices[0]
        if isinstance(first_choice, dict):
            finish_reason = str(first_choice.get("finish_reason", "")).strip() or "-"
            message = first_choice.get("message")
            if isinstance(message, dict):
                content = str(message.get("content", "")).strip()
                if content:
                    content_present = "yes"
    return {
        "model": str(payload.get("model", "")).strip() or "-",
        "finish_reason": finish_reason,
        "content_present": content_present,
    }


def _format_exception(exc: Exception) -> str:
    text = re.sub(r"\s+", " ", str(exc)).strip()
    if len(text) > 220:
        text = f"{text[:217]}..."
    return f"{type(exc).__name__}: {text}"


def _print_catalog_probe_results(
    *,
    access_token: str,
    project_id: str,
    location: str,
    candidates: list[PublisherModel],
    max_tokens: int,
) -> int:
    if not candidates:
        print("No publisher-model catalog entries matched the filters.")
        print("matched=0 available=0 unavailable=0")
        return 0

    available = 0
    unavailable = 0
    for candidate in candidates:
        try:
            payload = _probe_openapi_model(
                access_token=access_token,
                project_id=project_id,
                location=location,
                model=candidate.openapi_model_id,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            unavailable += 1
            print(
                "UNAVAILABLE "
                f"{candidate.openapi_model_id} | publisher={candidate.name} "
                f"| version={candidate.version_id} | stage={candidate.launch_stage} "
                f"| error={_format_exception(exc)}"
            )
            continue

        summary = _probe_summary(payload)
        available += 1
        print(
            "AVAILABLE "
            f"{candidate.openapi_model_id} | publisher={candidate.name} "
            f"| version={candidate.version_id} | stage={candidate.launch_stage} "
            f"| finish_reason={summary['finish_reason']} | content={summary['content_present']}"
        )

    print(f"matched={len(candidates)} available={available} unavailable={unavailable}")
    return 0


def main() -> int:
    args = _parse_args()
    key_path = DEFAULT_KEY_PATH
    if not key_path.is_file():
        raise SystemExit(f"Service-account key file not found: {key_path}")

    access_token = _load_access_token(key_path)
    project_id = _load_project_id(key_path)

    if args.describe:
        model_id = _normalize_publisher_model_id(args.describe)
        payload = _describe_model(access_token=access_token, model_id=model_id)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if args.probe_openapi:
        model = _normalize_openapi_model_id(args.probe_openapi)
        try:
            payload = _probe_openapi_model(
                access_token=access_token,
                project_id=project_id,
                location=args.location.strip(),
                model=model,
                max_tokens=args.max_tokens,
            )
        except Exception as exc:
            print(f"UNAVAILABLE {model} | error={_format_exception(exc)}")
            return 1
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    filter_value = _normalize_filter(args.contains)
    exclude_values = _normalize_excludes(args.exclude)
    family_value = _normalize_filter(args.family)
    models = _iter_models(access_token=access_token, page_size=args.page_size)
    visible_models = _select_catalog_models(
        raw_models=models,
        family=family_value,
        contains=filter_value,
        excludes=exclude_values,
        ga_only=args.ga_only,
    )

    if args.probe_matches:
        return _print_catalog_probe_results(
            access_token=access_token,
            project_id=project_id,
            location=args.location.strip(),
            candidates=visible_models,
            max_tokens=args.max_tokens,
        )

    for item in visible_models:
        print(
            f"{item.name} | openapi={item.openapi_model_id} "
            f"| version={item.version_id} | stage={item.launch_stage}"
        )
    print(f"total={len(visible_models)}")
    print(
        "note=results come from the live publishers/google/models catalog; use "
        "--probe-matches to verify selected ids through the runtime "
        "OpenAI-compatible endpoint before changing YKI_GOOGLE_TEXT_MODEL"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
