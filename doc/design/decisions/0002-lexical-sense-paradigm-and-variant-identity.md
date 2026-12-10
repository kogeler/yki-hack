# ADR-0002: Lexical Sense, Paradigm, and Variant Identity

Status: **Accepted / runtime and fresh-schema implementation complete; independent morphology review pending**  
Date: **2026-08-25**  
Owners: shared lexical inventory, morphology, and curriculum catalog

## Context

Before this decision, the workflow could use topic, mode, a broad lemma type,
and a generated form projection as proxies for lexical identity. That was
unsafe for homonyms, sense-dependent countability, proper names, defective
paradigms, consonant gradation, and standard/spoken variants. A limited
projected form set also cannot determine whether gradation belongs to the full
paradigm.

## Decision

### Lexeme identity

A lexeme is identified independently of topic and learner mode by:

`(language, canonical_lemma, pos, sense_key, paradigm_key)`.

- `canonical_lemma` preserves authoritative Finnish spelling and case; a
  separate normalized key is used only for lookup.
- `sense_key` identifies the topic-relevant lexical sense. Homonyms such as
  `laki` and `kuusi` never share a lexeme solely because spelling matches.
- `paradigm_key` identifies the inflectional paradigm for that lexeme/sense.
- Topic/mode/CEFR mappings reference a lexeme; they do not create another
  canonical lexeme.
- Proper-name status and POS are explicit. Canonical capitalization is never
  recovered by lowercasing a model candidate.

Count/mass behavior is a sense-level semantic/productivity property, not a
universal spelling-level type. The final catalog may retain pedagogical classes,
but storage records explicit number applicability/productivity evidence rather
than resolving every ambiguity with a countable default.

### Form and variant identity

A form realization is identified by:

`(lexeme_id, slot_id, variant_key, register)`.

- `slot_id` points to a fully specified feature bundle and surface shape.
- `variant_key="canonical"`, `register="standard"` is the default published
  YKI realization.
- Spoken/regional contractions are separate explicit variants with source and
  applicability evidence; mode never mutates the canonical form.
- A contextual sentence-initial capitalization is a realization rule, not a
  second lexical identity.
- Analytic forms store the full ordered surface and component roles (auxiliary,
  negative verb, lexical verb/participle, and required particles).
- Syncretic slots may share a normalized surface but remain distinct slot
  identities. Uniqueness cannot be based on surface text alone.

### Paradigm evidence and applicability

Consonant gradation is signed at lexeme/paradigm level with an evidence source,
not inferred from whether a small teaching projection visibly alternates.
Each lemma type also signs whether a full inflectional paradigm must be
assessed or gradation is structurally `not_applicable`; the current
non-inflecting `invariant` type uses the latter policy. A contradictory stable
status is rejected before lexical persistence, while `generation_error`
remains an operational result.

Each requested slot resolves to exactly one applicability state:

- `applicable`;
- `not_applicable`;
- `defective`;
- `rare_but_valid`;
- `generation_error`.

Only the first and explicitly approved `rare_but_valid` results can publish a
form. Linguistic non-applicability is terminal, not a provider retry. A
`generation_error` is operational and must not be represented as omission.

### Immutability

Once referenced by published content, lexeme identity, form identity, signed
morphology, applicability, and canonical surface are immutable. A later result
with the same identity converges on the first published record without issuing
an update. A genuinely different categorical paradigm requires a different
`paradigm_key`; a genuinely different approved form variant requires a distinct
`variant_key`/register identity. Explanatory evidence wording alone does not
create a second identity. Direct SQL mutation remains trigger-rejected.
ADR-0004 discards all pre-cutover content, so no legacy identity migration or
cross-epoch supersession mechanism is required.

## Consequences

- Shared lexemes can safely serve many topics/modes without silent homonym or
  register collisions.
- Storage and prompts carry more typed evidence, but deterministic validation
  becomes possible.
- Topic planning becomes a proposal flow; stable lexical identity is signed
  only after sense/paradigm resolution.

## Rejected alternatives

- Lemma string alone as identity.
- Topic or `real_life` mode embedded into canonical morphology.
- A binary count/mass default chosen without sense/productivity evidence.
- Gradation inferred only from generated target slots or suffix heuristics.
- Omitting any difficult form as “defective” without a typed reason.

## Contract and verification map

- [storage contract](../../contracts/storage.md): lexeme/form keys, variants, applicability, and
  immutability.
- [LLM/content contract](../../contracts/llm-content.md): typed sense/paradigm inputs and complete validator
  candidate.
- [shared supply contract](../../contracts/shared-supply.md): proposal/signing/publication lifecycle and typed
  terminal omission.
- [learner flow contract](../../contracts/learner-flow.md): mode chooses available variants but not identity.
- Required tests: homonyms, proper case, topic/mode reuse, sense-dependent
  number behavior, defective/invariant items, productive/nonproductive
  gradation, analytic token roles, syncretic surfaces, variant collisions, and
  immutable publication.

## References

- https://www.kielitoimistonsanakirja.fi/
- https://kielitoimistonohjepankki.fi/ohje/taivutustyyppeja-vierassanat-gallupeja-bloggaan-astevaihtelu/
