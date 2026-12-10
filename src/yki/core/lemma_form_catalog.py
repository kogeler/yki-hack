"""Canonical progressive lemma-form catalog and signed projections."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from yki.core.morphology import (
    ConsonantGradationPolicy,
    FormComponentRole,
    FormRegister,
    FormSurfaceShape,
    NumberBehavior,
    enum_values,
)

LOGGER = logging.getLogger(__name__)

ALLOWED_FORM_STAGES: tuple[str, ...] = ("core", "common", "secondary", "rare")
ALLOWED_PROJECTION_MODES: frozenset[str] = frozenset({"yki", "real_life"})
ALLOWED_VARIANT_REGISTERS = enum_values(FormRegister)
ALLOWED_SURFACE_SHAPES = enum_values(FormSurfaceShape)
ALLOWED_NUMBER_BEHAVIORS = enum_values(NumberBehavior)
ALLOWED_GRADATION_POLICIES = enum_values(ConsonantGradationPolicy)
ALLOWED_COMPONENT_ROLES = enum_values(FormComponentRole)
CEFR_LEVEL_ORDER: tuple[str, ...] = ("A1", "A2", "B1", "B2")

DEFAULT_LEMMA_FORM_CATALOG_PATH = (
    Path(__file__).resolve().parents[3] / "content" / "lemma_form_catalog.yml"
)
_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_SOURCE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _digest(payload: object) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _required_text(payload: dict[str, object], key: str, *, context: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{context} must define trimmed non-blank {key}")
    return value


def _string_tuple(value: object, *, context: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{context} must be a non-empty list")
    if any(not isinstance(item, str) for item in value):
        raise ValueError(f"{context} values must be strings")
    values = tuple(value)
    if any(not item or item != item.strip() for item in values):
        raise ValueError(f"{context} values must be trimmed and non-blank")
    if len(values) != len(set(values)):
        raise ValueError(f"{context} values must be unique")
    return values


def _required_bool(payload: dict[str, object], key: str, *, context: str) -> bool:
    value = payload.get(key)
    if type(value) is not bool:
        raise ValueError(f"{context} must define boolean {key}")
    return value


def _required_int(payload: dict[str, object], key: str, *, context: str) -> int:
    value = payload.get(key)
    if type(value) is not int:
        raise ValueError(f"{context} must define integer {key}")
    return value


def _morph_mapping(value: object, *, context: str) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{context} must be a non-empty mapping")
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key or key != key.strip():
            raise ValueError(f"{context} keys and values must be strings")
        if isinstance(item, str):
            if not item or item != item.strip():
                raise ValueError(f"{context} keys and values must be trimmed and non-blank")
            normalized = item
        elif key == "person" and type(item) is int and item in {1, 2, 3}:
            normalized = str(item)
        else:
            raise ValueError(f"{context} keys and values must be strings")
        result[key] = normalized
    return result


@dataclass(frozen=True)
class CatalogSource:
    """One authoritative source used by catalog review policies."""

    id: str
    authority: str
    title: str
    url: str
    accessed: str

    def to_signature_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "authority": self.authority,
            "title": self.title,
            "url": self.url,
            "accessed": self.accessed,
        }


@dataclass(frozen=True)
class SlotReviewPolicy:
    """Source-backed rationale shared by a coherent group of slots."""

    id: str
    rationale: str
    source_ids: tuple[str, ...]

    def to_signature_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "rationale": self.rationale,
            "source_ids": list(self.source_ids),
        }


@dataclass(frozen=True)
class LemmaTypeDefinition:
    """Human-readable and source-backed lemma-type metadata."""

    lemma_type: str
    family: str
    description: str
    form_key_fields: tuple[str, ...]
    korp_pos: str | None
    publishable: bool
    number_behavior: str
    gradation_policy: str
    source_ids: tuple[str, ...]

    def to_signature_dict(self) -> dict[str, object]:
        return {
            "lemma_type": self.lemma_type,
            "family": self.family,
            "description": self.description,
            "form_key_fields": list(self.form_key_fields),
            "korp_pos": self.korp_pos,
            "publishable": self.publishable,
            "number_behavior": self.number_behavior,
            "gradation_policy": self.gradation_policy,
            "source_ids": list(self.source_ids),
        }


@dataclass(frozen=True)
class CatalogVariant:
    """One explicit realization identity allowed for a grammatical slot."""

    variant_key: str
    language_register: str
    modes: tuple[str, ...]

    def to_signature_dict(self) -> dict[str, object]:
        return {
            "variant_key": self.variant_key,
            "language_register": self.language_register,
            "modes": list(self.modes),
        }


@dataclass(frozen=True)
class CatalogFormSlot:
    """One stable, fully specified grammatical target in the catalog."""

    id: str
    morph: dict[str, str]
    min_cefr: str
    stage: str
    catalog_order: int
    anchor_candidate: bool
    surface_shape: str
    component_roles: tuple[str, ...]
    variants: tuple[CatalogVariant, ...]
    review_policy: str
    allow_rare_but_valid: bool

    def variants_for_mode(self, mode: str) -> tuple[CatalogVariant, ...]:
        if mode not in ALLOWED_PROJECTION_MODES:
            raise ValueError(f"Unknown projection mode {mode!r}")
        return tuple(variant for variant in self.variants if mode in variant.modes)

    def to_prompt_dict(self, *, mode: str) -> dict[str, object]:
        """Return the complete provider-facing target identity."""
        return {
            "slot_id": self.id,
            "morph": dict(self.morph),
            "surface_shape": self.surface_shape,
            "component_roles": list(self.component_roles),
            "variants": [
                {
                    "variant_key": variant.variant_key,
                    "language_register": variant.language_register,
                }
                for variant in self.variants_for_mode(mode)
            ],
            "allow_rare_but_valid": self.allow_rare_but_valid,
        }

    def to_signature_dict(self) -> dict[str, object]:
        """Return every selection-relevant field in canonical form."""
        return {
            "id": self.id,
            "morph": dict(self.morph),
            "surface_shape": self.surface_shape,
            "component_roles": list(self.component_roles),
            "variants": [variant.to_signature_dict() for variant in self.variants],
            "review_policy": self.review_policy,
            "allow_rare_but_valid": self.allow_rare_but_valid,
            "min_cefr": self.min_cefr,
            "stage": self.stage,
            "catalog_order": self.catalog_order,
            "anchor_candidate": self.anchor_candidate,
        }

    def to_projection_signature_dict(self, *, mode: str) -> dict[str, object]:
        payload = self.to_signature_dict()
        payload["variants"] = [
            variant.to_signature_dict() for variant in self.variants_for_mode(mode)
        ]
        return payload


@dataclass(frozen=True)
class CatalogLemmaTypeProjection:
    """One deterministic cumulative, mode-aware lemma-type projection."""

    lemma_type: str
    max_cefr: str
    mode: str
    gradation_policy: str
    forms: tuple[CatalogFormSlot, ...]
    _projection_signature: str = field(repr=False)

    @property
    def slot_ids(self) -> tuple[str, ...]:
        return tuple(form.id for form in self.forms)

    @property
    def desired_count(self) -> int:
        return len(self.forms)

    @property
    def projection_signature(self) -> str:
        return self._projection_signature

    @property
    def anchor_candidates(self) -> tuple[CatalogFormSlot, ...]:
        return tuple(form for form in self.forms if form.anchor_candidate)

    def to_prompt_dict(self) -> dict[str, object]:
        return {
            "lemma_type": self.lemma_type,
            "gradation_policy": self.gradation_policy,
            "target_slots": [form.to_prompt_dict(mode=self.mode) for form in self.forms],
        }


@dataclass(frozen=True)
class LemmaFormCatalog:
    """Validated canonical catalog with signed runtime projections."""

    version: int
    catalog_id: str
    review_status: dict[str, str]
    sources: dict[str, CatalogSource]
    review_policies: dict[str, SlotReviewPolicy]
    removed_slots: tuple[dict[str, object], ...]
    source_basis: tuple[str, ...]
    purpose: str
    design_assumptions: dict[str, object]
    selection_rules: tuple[str, ...]
    lemma_type_definitions: dict[str, LemmaTypeDefinition]
    lemma_forms: dict[str, tuple[CatalogFormSlot, ...]]
    path: Path = field(repr=False)
    _catalog_content_signature: str = field(repr=False)

    @classmethod
    def load(cls, path: Path | None = None) -> LemmaFormCatalog:
        """Load and validate the canonical v3 YAML catalog."""
        resolved_path = path or DEFAULT_LEMMA_FORM_CATALOG_PATH
        LOGGER.debug("Loading lemma-form catalog path=%s", resolved_path)
        with resolved_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
        if not isinstance(raw, dict):
            raise ValueError("Lemma-form catalog root must be a mapping")

        version = _required_int(raw, "version", context="lemma-form catalog")
        if version != 3:
            raise ValueError(f"Unsupported lemma-form catalog version {version}; expected 3")
        catalog_id = _required_text(raw, "catalog_id", context="lemma-form catalog")
        purpose = _required_text(raw, "purpose", context="lemma-form catalog")
        source_basis = _string_tuple(raw.get("source_basis"), context="source_basis")
        selection_rules = _string_tuple(raw.get("selection_rules"), context="selection_rules")
        design_assumptions_raw = raw.get("design_assumptions")
        if not isinstance(design_assumptions_raw, dict) or not design_assumptions_raw:
            raise ValueError("design_assumptions must be a non-empty mapping")
        design_assumptions = dict(design_assumptions_raw)
        sources = cls._load_sources(raw.get("source_registry"))
        review_policies = cls._load_review_policies(raw.get("slot_review_policies"))
        definitions = cls._load_definitions(raw.get("lemma_type_definitions"))
        lemma_forms = cls._load_lemma_forms(raw.get("lemma_forms"), definitions=definitions)
        removed_slots = cls._load_removed_slots(raw.get("removed_v2_slots", []))
        review_status_raw = raw.get("review_status")
        if not isinstance(review_status_raw, dict):
            raise ValueError("review_status must be a mapping")
        review_status = {
            str(key): _required_text(review_status_raw, str(key), context="review_status")
            for key in review_status_raw
        }
        signature_payload = {
            "version": version,
            "catalog_id": catalog_id,
            "review_status": review_status,
            "source_registry": [sources[source_id].to_signature_dict() for source_id in sources],
            "slot_review_policies": [
                review_policies[policy_id].to_signature_dict() for policy_id in review_policies
            ],
            "removed_v2_slots": list(removed_slots),
            "source_basis": list(source_basis),
            "purpose": purpose,
            "design_assumptions": design_assumptions,
            "selection_rules": list(selection_rules),
            "lemma_type_definitions": [
                definitions[lemma_type].to_signature_dict() for lemma_type in definitions
            ],
            "lemma_forms": {
                lemma_type: [slot.to_signature_dict() for slot in lemma_forms[lemma_type]]
                for lemma_type in lemma_forms
            },
        }
        catalog = cls(
            version=version,
            catalog_id=catalog_id,
            review_status=review_status,
            sources=sources,
            review_policies=review_policies,
            removed_slots=removed_slots,
            source_basis=source_basis,
            purpose=purpose,
            design_assumptions=design_assumptions,
            selection_rules=selection_rules,
            lemma_type_definitions=definitions,
            lemma_forms=lemma_forms,
            path=resolved_path,
            _catalog_content_signature=_digest(signature_payload),
        )
        catalog._validate()
        LOGGER.info(
            "Lemma-form catalog loaded id=%s version=%d lemma_types=%d slots=%d path=%s",
            catalog.catalog_id,
            catalog.version,
            len(catalog.lemma_type_definitions),
            sum(len(forms) for forms in catalog.lemma_forms.values()),
            resolved_path,
        )
        return catalog

    @staticmethod
    def _load_sources(raw: object) -> dict[str, CatalogSource]:
        if not isinstance(raw, dict) or not raw:
            raise ValueError("source_registry must be a non-empty mapping")
        result: dict[str, CatalogSource] = {}
        for raw_id, value in raw.items():
            source_id = str(raw_id)
            if _SOURCE_ID_RE.fullmatch(source_id) is None or not isinstance(value, dict):
                raise ValueError(f"Invalid catalog source {source_id!r}")
            source = CatalogSource(
                id=source_id,
                authority=_required_text(value, "authority", context=f"source {source_id!r}"),
                title=_required_text(value, "title", context=f"source {source_id!r}"),
                url=_required_text(value, "url", context=f"source {source_id!r}"),
                accessed=_required_text(value, "accessed", context=f"source {source_id!r}"),
            )
            if not source.url.startswith("https://"):
                raise ValueError(f"Catalog source {source_id!r} must use HTTPS")
            result[source_id] = source
        return result

    @staticmethod
    def _load_review_policies(raw: object) -> dict[str, SlotReviewPolicy]:
        if not isinstance(raw, dict) or not raw:
            raise ValueError("slot_review_policies must be a non-empty mapping")
        result: dict[str, SlotReviewPolicy] = {}
        for raw_id, value in raw.items():
            policy_id = str(raw_id)
            if _ID_RE.fullmatch(policy_id) is None or not isinstance(value, dict):
                raise ValueError(f"Invalid slot review policy {policy_id!r}")
            result[policy_id] = SlotReviewPolicy(
                id=policy_id,
                rationale=_required_text(
                    value,
                    "rationale",
                    context=f"slot review policy {policy_id!r}",
                ),
                source_ids=_string_tuple(
                    value.get("source_ids"),
                    context=f"slot review policy {policy_id!r} source_ids",
                ),
            )
        return result

    @staticmethod
    def _load_definitions(raw: object) -> dict[str, LemmaTypeDefinition]:
        if not isinstance(raw, dict) or not raw:
            raise ValueError("lemma_type_definitions must be a non-empty mapping")
        result: dict[str, LemmaTypeDefinition] = {}
        for raw_lemma_type, payload in raw.items():
            lemma_type = str(raw_lemma_type)
            if _ID_RE.fullmatch(lemma_type) is None or not isinstance(payload, dict):
                raise ValueError(f"Invalid definition for lemma type {lemma_type!r}")
            raw_korp_pos = payload.get("korp_pos")
            if raw_korp_pos is None:
                korp_pos = None
            elif not isinstance(raw_korp_pos, str) or not raw_korp_pos.strip():
                raise ValueError(f"lemma type {lemma_type!r} must define string or null korp_pos")
            elif raw_korp_pos != raw_korp_pos.strip():
                raise ValueError(f"lemma type {lemma_type!r} korp_pos must be trimmed")
            else:
                korp_pos = raw_korp_pos
            result[lemma_type] = LemmaTypeDefinition(
                lemma_type=lemma_type,
                family=_required_text(payload, "family", context=f"lemma type {lemma_type!r}"),
                description=_required_text(
                    payload,
                    "description",
                    context=f"lemma type {lemma_type!r}",
                ),
                form_key_fields=_string_tuple(
                    payload.get("form_key_fields"),
                    context=f"lemma type {lemma_type!r} form_key_fields",
                ),
                korp_pos=korp_pos,
                publishable=_required_bool(
                    payload,
                    "publishable",
                    context=f"lemma type {lemma_type!r}",
                ),
                number_behavior=_required_text(
                    payload,
                    "number_behavior",
                    context=f"lemma type {lemma_type!r}",
                ),
                gradation_policy=_required_text(
                    payload,
                    "gradation_policy",
                    context=f"lemma type {lemma_type!r}",
                ),
                source_ids=_string_tuple(
                    payload.get("source_ids"),
                    context=f"lemma type {lemma_type!r} source_ids",
                ),
            )
        return result

    @classmethod
    def _load_lemma_forms(
        cls,
        raw: object,
        *,
        definitions: dict[str, LemmaTypeDefinition],
    ) -> dict[str, tuple[CatalogFormSlot, ...]]:
        if not isinstance(raw, dict) or not raw:
            raise ValueError("lemma_forms must be a non-empty mapping")
        unknown_types = set(raw) - set(definitions)
        missing_types = set(definitions) - set(raw)
        if unknown_types or missing_types:
            raise ValueError(
                "lemma_forms and lemma_type_definitions must have identical keys; "
                f"unknown={sorted(unknown_types)} missing={sorted(missing_types)}"
            )
        result: dict[str, tuple[CatalogFormSlot, ...]] = {}
        for lemma_type in definitions:
            raw_forms = raw[lemma_type]
            if not isinstance(raw_forms, list) or not raw_forms:
                raise ValueError(f"Lemma type {lemma_type!r} must define a non-empty form list")
            forms: list[CatalogFormSlot] = []
            for item in raw_forms:
                if not isinstance(item, dict):
                    raise ValueError(f"Slot in lemma type {lemma_type!r} must be a mapping")
                slot_id = _required_text(item, "id", context=f"slot in {lemma_type!r}")
                morph = _morph_mapping(
                    item.get("morph"),
                    context=f"slot {slot_id!r} in lemma type {lemma_type!r} morph",
                )
                raw_variants = item.get("variants")
                if not isinstance(raw_variants, list) or not raw_variants:
                    raise ValueError(
                        f"Slot {slot_id!r} in lemma type {lemma_type!r} must define variants"
                    )
                variants: list[CatalogVariant] = []
                for raw_variant in raw_variants:
                    if not isinstance(raw_variant, dict):
                        raise ValueError(f"Variant for {lemma_type}:{slot_id} must be a mapping")
                    variants.append(
                        CatalogVariant(
                            variant_key=_required_text(
                                raw_variant,
                                "variant_key",
                                context=f"variant for {lemma_type}:{slot_id}",
                            ),
                            language_register=_required_text(
                                raw_variant,
                                "language_register",
                                context=f"variant for {lemma_type}:{slot_id}",
                            ),
                            modes=_string_tuple(
                                raw_variant.get("modes"),
                                context=f"variant for {lemma_type}:{slot_id} modes",
                            ),
                        )
                    )
                forms.append(
                    CatalogFormSlot(
                        id=slot_id,
                        morph=morph,
                        surface_shape=_required_text(
                            item,
                            "surface_shape",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                        component_roles=_string_tuple(
                            item.get("component_roles"),
                            context=f"slot {lemma_type}:{slot_id} component_roles",
                        ),
                        variants=tuple(variants),
                        review_policy=_required_text(
                            item,
                            "review_policy",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                        allow_rare_but_valid=_required_bool(
                            item,
                            "allow_rare_but_valid",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                        min_cefr=_required_text(
                            item,
                            "min_cefr",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                        stage=_required_text(
                            item,
                            "stage",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                        catalog_order=_required_int(
                            item,
                            "catalog_order",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                        anchor_candidate=_required_bool(
                            item,
                            "anchor_candidate",
                            context=f"slot {lemma_type}:{slot_id}",
                        ),
                    )
                )
            result[lemma_type] = tuple(forms)
        return result

    @staticmethod
    def _load_removed_slots(raw: object) -> tuple[dict[str, object], ...]:
        if not isinstance(raw, list):
            raise ValueError("removed_v2_slots must be a list")
        result: list[dict[str, object]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("removed_v2_slots entries must be mappings")
            identity = _required_text(item, "identity", context="removed v2 slot")
            reason = _required_text(item, "reason", context=f"removed v2 slot {identity!r}")
            source_ids = _string_tuple(
                item.get("source_ids"),
                context=f"removed v2 slot {identity!r} source_ids",
            )
            if identity in seen:
                raise ValueError(f"Duplicate removed v2 slot identity {identity!r}")
            seen.add(identity)
            result.append({"identity": identity, "reason": reason, "source_ids": list(source_ids)})
        return tuple(result)

    @property
    def catalog_content_signature(self) -> str:
        return self._catalog_content_signature

    def durable_projection_signature(self, max_cefr: str, mode: str) -> str:
        """Sign catalog content plus every type projection eligible at this boundary."""
        projections = [
            {
                "lemma_type": lemma_type,
                "projection_signature": self.get_projection(
                    lemma_type,
                    max_cefr,
                    mode,
                ).projection_signature,
            }
            for lemma_type in sorted(self.lemma_forms)
        ]
        return _digest(
            {
                "catalog_content_signature": self.catalog_content_signature,
                "max_cefr": max_cefr,
                "mode": mode,
                "eligible_type_projections": projections,
            }
        )

    def _validate(self) -> None:
        if not self.catalog_id:
            raise ValueError("catalog_id must not be empty")
        if self.review_status.get("finnish_reviewer") not in {"pending", "approved"}:
            raise ValueError("review_status.finnish_reviewer must be pending or approved")
        source_ids = set(self.sources)
        for policy in self.review_policies.values():
            unknown_sources = set(policy.source_ids) - source_ids
            if unknown_sources:
                raise ValueError(
                    f"Review policy {policy.id!r} references unknown sources: "
                    f"{sorted(unknown_sources)}"
                )
        for definition in self.lemma_type_definitions.values():
            unknown_sources = set(definition.source_ids) - source_ids
            if unknown_sources:
                raise ValueError(
                    f"Lemma type {definition.lemma_type!r} references unknown sources: "
                    f"{sorted(unknown_sources)}"
                )
            if definition.number_behavior not in ALLOWED_NUMBER_BEHAVIORS:
                raise ValueError(
                    f"Lemma type {definition.lemma_type!r} has invalid number_behavior"
                )
            if definition.gradation_policy not in ALLOWED_GRADATION_POLICIES:
                raise ValueError(
                    f"Lemma type {definition.lemma_type!r} has invalid gradation_policy"
                )
        for removed in self.removed_slots:
            unknown_sources = set(removed["source_ids"]) - source_ids
            if unknown_sources:
                raise ValueError(
                    f"Removed slot {removed['identity']!r} references unknown sources: "
                    f"{sorted(unknown_sources)}"
                )

        for lemma_type, forms in self.lemma_forms.items():
            seen: set[str] = set()
            anchors = 0
            for expected_order, slot in enumerate(forms, start=1):
                if _ID_RE.fullmatch(slot.id) is None:
                    raise ValueError(f"Invalid slot id {slot.id!r} in lemma type {lemma_type!r}")
                if slot.id in seen:
                    raise ValueError(f"Duplicate slot id {slot.id!r} in lemma type {lemma_type!r}")
                seen.add(slot.id)
                if slot.surface_shape not in ALLOWED_SURFACE_SHAPES:
                    raise ValueError(
                        f"Invalid surface_shape {slot.surface_shape!r} for {lemma_type}:{slot.id}"
                    )
                if not set(slot.component_roles).issubset(ALLOWED_COMPONENT_ROLES):
                    raise ValueError(f"Invalid component role for {lemma_type}:{slot.id}")
                if slot.surface_shape == "synthetic" and slot.component_roles != ("lexical",):
                    raise ValueError(
                        f"Synthetic slot {lemma_type}:{slot.id} must have one lexical component"
                    )
                if slot.surface_shape == "analytic" and len(slot.component_roles) < 2:
                    raise ValueError(
                        f"Analytic slot {lemma_type}:{slot.id} must define component roles"
                    )
                if slot.review_policy not in self.review_policies:
                    raise ValueError(
                        f"Slot {lemma_type}:{slot.id} references unknown review policy"
                    )
                if slot.min_cefr not in CEFR_LEVEL_ORDER:
                    raise ValueError(
                        f"Invalid min_cefr {slot.min_cefr!r} for {lemma_type}:{slot.id}"
                    )
                if slot.stage not in ALLOWED_FORM_STAGES:
                    raise ValueError(f"Invalid stage {slot.stage!r} for {lemma_type}:{slot.id}")
                if slot.catalog_order != expected_order:
                    raise ValueError(
                        f"Non-contiguous catalog_order for {lemma_type}:{slot.id}: "
                        f"expected {expected_order}, got {slot.catalog_order}"
                    )
                if slot.allow_rare_but_valid and slot.stage != "rare":
                    raise ValueError(
                        f"Only rare slots may allow rare_but_valid: {lemma_type}:{slot.id}"
                    )
                variant_keys: set[tuple[str, str]] = set()
                canonical_standard = False
                for variant in slot.variants:
                    identity = (variant.variant_key, variant.language_register)
                    if _ID_RE.fullmatch(variant.variant_key) is None or identity in variant_keys:
                        raise ValueError(f"Invalid/duplicate variant for {lemma_type}:{slot.id}")
                    variant_keys.add(identity)
                    if variant.language_register not in ALLOWED_VARIANT_REGISTERS:
                        raise ValueError(f"Invalid variant register for {lemma_type}:{slot.id}")
                    if not set(variant.modes).issubset(ALLOWED_PROJECTION_MODES):
                        raise ValueError(f"Invalid variant modes for {lemma_type}:{slot.id}")
                    if (
                        variant.variant_key == "canonical"
                        and variant.language_register == "standard"
                        and set(variant.modes) == set(ALLOWED_PROJECTION_MODES)
                    ):
                        canonical_standard = True
                if not canonical_standard:
                    raise ValueError(
                        f"Slot {lemma_type}:{slot.id} must retain canonical standard in both modes"
                    )
                anchors += int(slot.anchor_candidate)
            if not any(slot.stage == "core" for slot in forms):
                raise ValueError(f"Lemma type {lemma_type!r} must define at least one core form")
            if anchors != 1:
                raise ValueError(
                    f"Lemma type {lemma_type!r} must define exactly one anchor candidate; got {anchors}"
                )

    def get_projection(
        self,
        lemma_type: str,
        max_cefr: str,
        mode: str,
    ) -> CatalogLemmaTypeProjection:
        """Return a strict cumulative and mode-aware projection."""
        if lemma_type not in self.lemma_forms:
            raise KeyError(f"Unknown lemma type {lemma_type!r}")
        if max_cefr not in CEFR_LEVEL_ORDER:
            raise KeyError(f"Unknown catalog CEFR level {max_cefr!r}")
        if mode not in ALLOWED_PROJECTION_MODES:
            raise ValueError(
                f"Unknown projection mode {mode!r}; expected one of "
                f"{sorted(ALLOWED_PROJECTION_MODES)}"
            )
        max_level_index = CEFR_LEVEL_ORDER.index(max_cefr)
        forms = tuple(
            slot
            for slot in self.lemma_forms[lemma_type]
            if CEFR_LEVEL_ORDER.index(slot.min_cefr) <= max_level_index
            and slot.variants_for_mode(mode)
        )
        if not forms:
            raise ValueError(
                f"Projection for lemma type {lemma_type!r}, max_cefr={max_cefr!r}, "
                f"mode={mode!r} is empty"
            )
        anchor_candidates = tuple(slot for slot in forms if slot.anchor_candidate)
        if not anchor_candidates:
            raise ValueError(
                f"Projection for lemma type {lemma_type!r}, max_cefr={max_cefr!r}, "
                f"mode={mode!r} has no compatible anchor"
            )
        signature_payload = {
            "catalog_id": self.catalog_id,
            "version": self.version,
            "lemma_type_definition": self.lemma_type_definitions[lemma_type].to_signature_dict(),
            "max_cefr": max_cefr,
            "mode": mode,
            "eligible_forms": [slot.to_projection_signature_dict(mode=mode) for slot in forms],
        }
        return CatalogLemmaTypeProjection(
            lemma_type=lemma_type,
            max_cefr=max_cefr,
            mode=mode,
            gradation_policy=self.lemma_type_definitions[lemma_type].gradation_policy,
            forms=forms,
            _projection_signature=_digest(signature_payload),
        )

    def lemma_type_prompt_payload(self) -> dict[str, object]:
        return {
            lemma_type: definition.to_signature_dict()
            for lemma_type, definition in self.lemma_type_definitions.items()
        }

    def selection_rules_payload(self) -> list[str]:
        return list(self.selection_rules)

    def slot_source_ids(self, lemma_type: str, slot: CatalogFormSlot) -> tuple[str, ...]:
        definition = self.lemma_type_definitions[lemma_type]
        policy = self.review_policies[slot.review_policy]
        return tuple(dict.fromkeys((*definition.source_ids, *policy.source_ids)))

    def audit_rows(self) -> tuple[dict[str, object], ...]:
        """Return one explicit review/source row for every active slot."""
        return tuple(
            {
                "lemma_type": lemma_type,
                "slot_id": slot.id,
                "review_policy": slot.review_policy,
                "source_ids": list(self.slot_source_ids(lemma_type, slot)),
                "reviewer_status": self.review_status["finnish_reviewer"],
            }
            for lemma_type, forms in self.lemma_forms.items()
            for slot in forms
        )
