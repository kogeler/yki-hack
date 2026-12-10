# Grammar Note Levels Implementation Plan

> Historical execution record status: completed on 2026-08-26. The
> learner-flow, LLM/content, and storage contracts remain authoritative.

## Goal

Give each learner three independently selectable grammar-note levels:
`off`, `standard`, and `advanced`. New/reset users default to `standard`.
Generate the standard and advanced notes as distinct fields of every learning
unit, persist them as distinct immutable card-version columns, and select the
learner-visible field only at presentation time.

No upgrade migration or compatibility bridge will be added. The per-user and
shared-inventory databases will each receive a new canonical fresh-only target
schema version, and incompatible existing databases will continue to fail with
the repository's wipe-required guidance.

## Learner-facing contract and note templates

The `/grammar_notes` command opens an inline keyboard with three values:

- `off`: send no NOTICING message at all;
- `standard`: the default, compact morphology-oriented note;
- `advanced`: the richer lexical and usage note.

The selected setting applies to novel lesson cards and their full replay after a
restart. Review keeps its existing retrieval-first flow and does not introduce
a new grammar-note message. The setting does not change shared card identity,
generation demand, scheduling, SRS, or TTS.

The LLM must return ready-to-display plain text using these exact line labels.
The Telegram formatter owns only the outer `На заметку` heading and HTML
escaping. POS, register, slot, concrete form, and agreement are control metadata
only; neither field may add standalone `Часть речи:`, `Регистр:`, `Форма:`, or
`Согласование:` lines.

Standard template:

```text
Начальная форма: <Finnish lemma>
KPT: <exact alternation, for example kk → k>
```

The `KPT` line is omitted when the lexeme has no consonant gradation. When the
lexeme has gradation but the concrete target form does not visibly alternate
relative to the lemma, use `KPT: есть`; never invent an alternation. Any named
grade pair must come from the authoritative full-paradigm gradation assessment,
and its direction must describe the lemma-to-target realization.

Every advanced note starts with these two required lines:

```text
Начальная форма: <Finnish lemma>
Значение: <main contextual meaning in Russian>
```

This is only the common prefix, not the whole advanced template. It is followed
by every applicable block below. If the lexeme has consonant gradation, append
`KPT: есть`; otherwise omit the line. Advanced mode never names the exact
alternation.

For a verb with an established rection, the full shape is:

```text
Начальная форма: <Finnish lemma>
Значение: <main contextual meaning in Russian>
KPT: есть
Ректио: <lemma> + <case/question or infinitive pattern>
Пример: <Finnish example> — <Russian translation>
```

For a noun, the full shape is:

```text
Начальная форма: <Finnish lemma>
Значение: <main contextual meaning in Russian>
KPT: есть
Однокоренные слова: <one to four comma-separated common Finnish words>
```

For an adjective, the full shape is:

```text
Начальная форма: <Finnish lemma>
Значение: <main contextual meaning in Russian>
KPT: есть
Сравнение: <Finnish comparative>; <Finnish superlative>
```

In each full shape above, the `KPT` line remains conditional. For a genuinely
non-comparable adjective, use `Сравнение: не образуется`. For a verb
whose selected sense has no established lexical rection, omit both the rection
and example lines rather than inventing them.

Finally, in `real_life` mode, append this additional line after the POS-specific
block when either the keyword's final lexical register or the concrete target
form's register is `general_spoken` or `informal`:

```text
Литературная форма: <standard Finnish equivalent>
```

Thus the required conditional sections are:

- verb with an established rection:
  `Ректио: <lemma> + <case/question or infinitive pattern>` and
  `Пример: <Finnish example> — <Russian translation>`;
- verb without an established rection: no invented rection or example lines;
- noun: `Однокоренные слова: <one to four comma-separated common Finnish words>`;
- comparable adjective: `Сравнение: <comparative>; <superlative>`;
- non-comparable adjective: `Сравнение: не образуется`;
- `real_life` target whose final lexical register or concrete target-form
  register is `general_spoken` or `informal`:
  `Литературная форма: <standard Finnish equivalent>`.

The supplied POS, required resolved `sense_gloss_ru`, authoritative
full-paradigm consonant-gradation assessment and its agreeing Boolean flag,
final lexical register, target-form register, mode, lemma, surface, slot, topic,
and CEFR are authoritative prompt inputs. A named standard-note alternation must
use a strong/weak pair from that assessment. The generator and independent
validator must check the appropriate template, Russian/Finnish field languages,
target-sense fit, and the no-invention rules.

For a noun, the LLM chooses the count from the genuinely available common
same-root Finnish words. It emits between one and four items, ordered by common
usage, and never pads the list. If it cannot identify even one defensible common
same-root word, it omits the line instead of fabricating an item.

## Implementation sequence

1. Extend the domain model with `GrammarNoteLevel` and replace the single note
   field in `LearningUnitOutput` and `InventoryCardContent` with
   `grammar_note_standard` and `grammar_note_advanced`.
2. Extend stable lexeme storage and `SupplyTarget` hydration with the definitive
   lexical register, required resolved Russian sense gloss, POS, full
   consonant-gradation evidence, and target-form register metadata. Preserve the
   final register and its evidence in the strict type-resolution checkpoint and
   include the hydrated typed values in generation and validation inputs. Permit
   no empty checkpoint and converge all same-lexeme resolution fields on the
   first immutable reservation row under the reservation transaction.
3. Rewrite the learning-unit generator/validator policies for the exact note
   templates, rotate both PromptSpec versions, and update structural validation,
   prompt inventory samples, and the current offline evaluation fixture.
4. Advance the shared-inventory canonical target schema and replace
   `card_versions.grammar_note` with the two required non-blank note columns.
   Update every insert, equality check, hydration query, row mapper, trigger,
   and inventory integrity test.
5. Advance the per-user canonical target schema, seed
   `grammar_note_level=standard`, and add typed repository accessors with a safe
   standard fallback for corrupt persisted text.
6. Add `/grammar_notes`, its keyboard/callback, command-menu/help text, and
   application wiring. Resolve the setting from durable storage whenever a card
   is displayed so restart/replay and mid-session changes are deterministic.
7. Make lesson delivery omit the NOTICING send in `off`; otherwise select the
   corresponding stored note, while preserving confirmation-after-final-send
   semantics and the existing retrieval-first review flow.
8. Update the learner-flow, LLM/content, storage, and prompt-evaluation
   contracts plus schema/prompt rollout identity documentation.
9. Add focused schema, repository, prompt, formatter, command, conversation,
   supply, hydration, and replay tests. Update shared fixtures mechanically.
10. Run focused offline tests, prompt inventory/evaluation, Ruff lint/format,
    the complete unit suite, and the complete 16-worker integration suite. Do
    not contact an LLM, Korp, Telegram, TTS, or any other live provider.

## Acceptance criteria

- A fresh user DB stores `standard`; command and callback round-trip all three
  enum values, and invalid callback or stored text cannot enable an unknown
  mode.
- `off` sends no grammar-note message; `standard` and `advanced` each display
  only their own stored field with correct escaping.
- Both note fields are required by the strict provider schema, independently
  validated, checkpointed, stored, hydrated, and immutable.
- Prompt input contains the required resolved sense and authoritative metadata
  needed for POS-, evidence-backed KPT-, and either-source spoken-register
  requirements. Final `unknown`/`regional` resolutions and YKI-mode
  `general_spoken`/`informal` mismatches cannot enter stable inventory.
- The canonical fresh schemas contain no legacy `grammar_note` column and no
  upgrade SQL.
- Contract documentation and offline fixtures describe the same templates and
  defaults as runtime code.
- All prescribed provider-free checks pass; no live calls or deployment occur.

## Execution result

Completed as specified. The implementation introduced per-user schema v6,
shared-inventory schema v11, learning-unit PromptSpecs 4.0.1, content policy
`learning-unit-v2`, and canonical offline eval fixture v5. Standard and advanced
notes are generated, validated, stored, and hydrated independently; presentation
selects one or omits NOTICING from the durable learner preference. Final lexical
register and its evidence come from sense/type resolution rather than the topic
candidate proposal. Lexical register is persisted independently from concrete
form register, and either one being spoken/informal triggers the literary
equivalent in `real_life`; the resolved sense gloss and full gradation evidence
are also hydrated as required prompt inputs.

Provider-free verification completed on 2026-08-26:

- prompt inventory generated successfully;
- deterministic prompt evaluation passed 36/36 cases;
- full unit suite passed 1049 tests;
- full 16-worker integration suite passed 320 tests;
- Ruff lint/format, compile, documentation consistency, historical fixture
  hashes, and `git diff --check` passed.

Subsequent operator-approved Codex live acceptance added four deterministic
card rows covering the maximum applicable advanced verb and noun sections plus
both adjective variants. Initial run `20260826_162003_18950` exposed ambiguous
generation/QA template wording and finished 4/8 with a clean trace audit. After
the PromptSpec 4.0.1 correction, unchanged-scope run
`20260826_163841_27243` passed 8/8 in 434.37 seconds: 36 online calls, 493,640
tokens, 36 distinct production-archived threads, zero batch/retry/token-limit
events, and trace-audit exit zero. All six content stores passed integrity
checks; their service/shared schemas were 10/11. No Google/Vertex, direct
OpenAI/TTS, Telegram, deployment, or production-state operation was performed.

## Post-acceptance usability correction

Operator review of a generated greeting card found two learner-facing defects:
the technical Russian label `Лемма` and speaker names such as `Aino:`/`Mikko:`
inside every dialogue turn. The active templates above now use
`Начальная форма`, and every Finnish/Russian turn has the exact shape
`— <utterance>`. The dash remains as the visual turn marker; `A:`/`B:`, names,
roles, and labels after the dash are rejected by both prompt policy and the
provider-free structural gate. Generation and independent-validation
PromptSpecs were rotated together to `4.1.0`; canonical eval fixture v5 now has
SHA-256
`498df28b12c56859863be23dab8916225072fa177daa1ee621dd23da219a83b0`.

No saved-card migration or compatibility transformation is part of this
correction: the operator will wipe the databases before generating new cards.
The earlier `4.0.1` live run remains historical cost/provider evidence and does
not attest the corrected `4.1.0` prompt text. A new provider run would require
separate current authorization under `LT16`.

Provider-free verification of the correction passed the 36/36 canonical prompt
evaluation, 1062 unit tests, and 320 integration tests with the prescribed 16
workers. Prompt inventory generation, Ruff lint/format, live-test collection,
and `git diff --check` also passed. No provider, Korp, Telegram, deployment, or
database migration was run.
