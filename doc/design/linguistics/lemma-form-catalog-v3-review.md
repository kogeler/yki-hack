# Lemma-Form Catalog v3 Review Record

Status: **source pre-review complete; independent Finnish review and gold promotion pending**  
Review date: **2026-08-25**  
Catalog: [`content/lemma_form_catalog.yml`](../../../content/lemma_form_catalog.yml)  
Catalog signature: `12adf47a2b61acad93720daea66c452bb814954e88c6c6d797838a9681d12815`

## Scope and authority

This record describes the implemented catalog-v3 policy without presenting it
as an official CEFR grammar list. Finnish morphology and register claims are
grounded in the Kotus/VISK sources registered in the catalog. YKI and CEFR
sources motivate practical communication coverage; exact A1–B2 slot placement,
stage, and anchor choice remain versioned local curriculum policy.

The canonical per-slot review manifest is the YAML catalog itself. Every one of
its 287 active slots contains a unique lemma-type-local ID, feature bundle,
surface shape, ordered component roles, finite variant identities, CEFR/stage
placement, anchor flag, review-policy ID, and `rare_but_valid` permission.
`LemmaFormCatalog.audit_rows()` joins every slot's
lemma-type sources with its review-policy sources; the catalog validator and
`tests/unit/test_lemma_form_catalog.py` require exactly one complete audit row
per active slot.

## Implemented projection inventory

Counts are cumulative `A1 / A2 / B1 / B2` projections.

| Lemma type | Active slots | Projection counts | Main review policy |
|---|---:|---|---|
| `noun_countable` | 23 | 10 / 18 / 22 / 23 | core, local, secondary, and marked nominal cases |
| `noun_mass` | 12 | 9 / 9 / 11 / 12 | singular-dominant nominal projection |
| `noun_plural_only` | 11 | 9 / 9 / 11 / 11 | plural-only nominal projection |
| `proper_noun` | 11 | 9 / 9 / 11 / 11 | detection-only; not publishable |
| `adjective_non_comparable` | 25 | 10 / 18 / 22 / 25 | nominal cases without comparison |
| `adjective_comparable` | 29 | 10 / 20 / 25 / 29 | nominal cases plus sourced comparison |
| `verb_full` | 101 | 15 / 51 / 79 / 101 | finite, compound-tense, passive, infinitive, and participle policies |
| `pronoun_nominal` | 23 | 10 / 18 / 22 / 23 | nominal cases |
| `pronoun_personal` | 12 | 10 / 10 / 12 / 12 | inherent person/number only |
| `numeral_cardinal` | 11 | 3 / 9 / 11 / 11 | cardinal nominal projection |
| `numeral_ordinal` | 25 | 10 / 18 / 22 / 25 | ordinal/adjectival nominal projection |
| `adverb_comparable` | 3 | 1 / 2 / 3 / 3 | base, comparative, superlative |
| `invariant` | 1 | 1 / 1 / 1 / 1 | one canonical base form |

The catalog currently contains 226 synthetic and 61 analytic slots. All 287
finite variants are `canonical` + `standard`; no spoken/regional realization is
invented merely because mode is `real_life`. All 23 `rare` slots permit a
lexeme-specific `rare_but_valid` outcome.

## Material v3 decisions

- Active perfect enters at A2, active pluperfect at B1, and active conditional
  perfect at B2 before later passive/marked material.
- Analytic forms name every ordered token role, including negative verb,
  auxiliary/connegative auxiliary, and lexical participle where applicable.
- Bare comitative/instructive targets were removed where possessor or governing
  construction information was underspecified.
- `-minen` is not treated as an ordinary infinitive cell; the underspecified
  long first-infinitive translative/possessor target is also removed.
- Count/mass and number behavior are resolved for the topic-relevant sense and
  carried as explicit evidence. An unresolved boundary must not default to
  `noun_countable`.
- Consonant gradation is assessed over the full paradigm for every inflecting
  lemma type. The signed type policy requires `not_applicable` for the
  `invariant` type, which has no inflectional paradigm; runtime rejects a stable
  contradictory status before any lexical write. The result and source are
  stored at lexeme/paradigm level rather than inferred from a small teaching
  projection.
- Every requested slot returns `applicable`, `not_applicable`, `defective`,
  `rare_but_valid`, or `generation_error`. Only the first and catalog-approved
  rare result publish variants. Operational generation errors never enter the
  shared linguistic inventory.
- Published lexeme, form, and slot-assessment records are convergence winners:
  later same-identity drift reuses the first published record, while triggers
  continue to reject direct mutation.

## Verification completed without a provider

- Catalog loading, source/reference integrity, projection counts, signature
  sensitivity, finite variants, analytic roles, anchor presence, and
  removed-slot checks are executable unit tests.
- Strict form schemas and prompt inputs support 128 slot results, covering the
  largest current projection of 101 verb slots.
- Shared schema v11 separates lexeme, variant-qualified form, and terminal slot
  assessment identity; fresh bootstrap and trigger/integrity tests are green.
- Runtime and integration tests cover exact slot coverage, syncretic surfaces,
  Korp prior fallback, published-record convergence, full-paradigm gradation
  hydration, generation-error rejection before writes, and bounded backoff for
  an unrealizable anchor.
- The canonical offline eval fixture is v5. Its structural graders cover signed
  slot applicability, canonical standard surface, and gradation status, but its
  semantic cases remain `pending_human_review`.

## Optional independent gold promotion

This document is not Finnish-speaker approval. The catalog's
`review_status.finnish_reviewer` remains `pending`, and
`review_status.gold_fixtures` remains `pending_human_review`. To promote the
fixture set to independently reviewed human gold, qualified reviewers must:

1. inspect all active lemma-type and slot decisions, including register,
   productivity, defectiveness, analytic token roles, and A1–B2 placement;
2. retain two independent labels per applicable semantic axis under
   [prompt evaluation contract](../../contracts/prompt-evaluation.md), with Finnish competence
   for morphology/register and Russian competence for translation axes;
3. cite source evidence for morphology, sense, and register judgments;
4. adjudicate disagreements without deleting original labels;
5. expand the morphology gold set until every required boundary stratum is
   present, then run the fail-closed `--require-reviewed` gate; and
6. update the catalog review status and signature only with the reviewed
   catalog, fixtures, tests, and this record in the same change.

Until that evidence exists, no agent may claim that the Finnish
morphology/register gold gate passed. This optional promotion does not block
source-backed prompt fixes, structural verification, or established-flow
compatibility work.
