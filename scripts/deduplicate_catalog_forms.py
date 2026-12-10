#!/usr/bin/env python3
"""Validate or canonically format the v3 lemma-form catalog.

The historical catalog duplicated cumulative forms under CEFR level blocks and
needed a destructive ``dedup`` operation.  Catalog v3 stores each slot exactly
once, so the safe replacement validates the complete schema and can normalize
YAML without reconstructing or dropping unknown sections.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from yki.core.lemma_form_catalog import LemmaFormCatalog


CATALOG_PATH = Path(__file__).resolve().parent.parent / "content" / "lemma_form_catalog.yml"


def _canonical_yaml(path: Path) -> str:
    with path.open(encoding="utf-8") as stream:
        payload = yaml.safe_load(stream)
    if not isinstance(payload, dict):
        raise ValueError("Lemma-form catalog root must be a mapping")
    return yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        width=100,
    )


def _validate(path: Path) -> LemmaFormCatalog:
    catalog = LemmaFormCatalog.load(path)
    active_slots = sum(len(slots) for slots in catalog.lemma_forms.values())
    audit_rows = catalog.audit_rows()
    if len(audit_rows) != active_slots:
        raise ValueError(
            f"Catalog audit coverage mismatch: slots={active_slots} rows={len(audit_rows)}"
        )
    return catalog


def _cmd_check(path: Path) -> int:
    catalog = _validate(path)
    text = path.read_text(encoding="utf-8")
    canonical = _canonical_yaml(path)
    if text != canonical:
        print("Catalog is valid but not canonically formatted", file=sys.stderr)
        return 1
    print(
        "Catalog valid: "
        f"version={catalog.version} "
        f"types={len(catalog.lemma_forms)} "
        f"slots={len(catalog.audit_rows())} "
        f"signature={catalog.catalog_content_signature}"
    )
    return 0


def _cmd_format(path: Path, *, dry_run: bool) -> int:
    _validate(path)
    original = path.read_text(encoding="utf-8")
    canonical = _canonical_yaml(path)
    if original == canonical:
        print("Catalog is already canonically formatted")
        return 0
    if dry_run:
        print("Catalog formatting would change the file")
        return 1
    path.write_text(canonical, encoding="utf-8")
    _validate(path)
    print(f"Catalog formatted: {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "format"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--path", type=Path, default=CATALOG_PATH)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            if args.dry_run:
                parser.error("--dry-run is valid only with 'format'")
            return _cmd_check(args.path)
        return _cmd_format(args.path, dry_run=args.dry_run)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"Catalog validation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
