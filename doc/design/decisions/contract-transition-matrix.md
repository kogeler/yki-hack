# Prompt-System Contract Transition Matrix

Status: **Accepted design; scope correction and Phases 3–7 implemented**  
Date: **2026-08-26**

This matrix originated at the Phase 2 design gate. Each row now also records
whether the target is implemented, partially implemented, or still pending;
behavioral contracts change only with matching code and tests.

| Contract clauses | Target change | Phase | Status | Required same-change evidence |
|---|---|---|---|---|
| `LC1`, `LC2a`, `LC5`–`LC9a`, `LC18`–`LC23b` | PromptSpec-aware capability object; developer authority; fresh task/role attempts; typed terminal outcomes; bounded fresh retries; tool attestation | 3 | Implemented | Codex client/protocol unit tests, attempt traces, isolation/reset tests |
| `LC2`, `LC3`–`LC3a`, `LC18`, `LC19b`–`LC19c`, `LC21`, `LC25a`, `P25`–`P29`, `C11`–`C12a` | Fail-closed legacy adapters: PromptSpec attestation before I/O and after Batch echo reconstruction, raw strict JSON, typed terminal outcomes, exact-schema one-card Batch, terminal-versus-transient recovery, and one final logical result trace | Post-review hardening | Implemented offline; external Google/OpenAI compatibility unclaimed | OpenAI/Google client, Batch collector, recovery, configuration, trace, and documentation-consistency tests; no legacy-provider live traffic |
| `LC24`–`LC35`, `LC38`–`LC40` | Stable task policy at developer authority, typed data-only turns, blind QA, no rejected-draft history, one invariant owner | 3 and 6 | Implemented; optional human-gold promotion remains pending | Rendered PromptSpec snapshots, deterministic family eval, and current exact-fingerprint injection/success-path traces |
| `LC10`–`LC17`, `LC41`–`LC47` | Strict bounded flat unit/feedback schemas, complete form candidate, and typed issues/applicability | 4 and 5 | Implemented | Schema/property tests, semantic fixtures, publication gates |
| `LC35a`, `LC42`–`LC49a` | Catalog v3 identity/evidence and signed sense/paradigm/variant projections | 5 | Runtime/storage implemented; independent morphology gold pending | Catalog validation, morphology gold, Korp evidence tests |
| `LF2`, `LF5`–`LF9`, `LF26`–`LF35` | Preserve established mini-dialogue rendering, exercise kinds, binary feedback, and session behavior | Scope correction and 6 | Implemented with established behavior preserved | Conversation/integration compatibility tests and prompt evals |
| `LF18` | Archive unfinished learner-feedback threads, delete successful attempt rows, and retain failed cleanup rows as retry handles on reset | 3 | Implemented | Reset lifecycle unit/integration tests with partial failure and retryability |
| `LF47`–`LF52` | Preserve existing form-disclosure scheduling without a modality/task-shape scheduler | Scope correction and 5 | Implemented | Pure-policy tests and learner-flow integration coverage |
| `S5`–`S8` | Replace the remaining incremental path with exact-version consolidated fresh bootstraps; reject every other schema | 3–5 finalization | Implemented | Empty bootstrap, idempotence, old/unversioned rejection, schema snapshot/integrity tests |
| `S12`–`S15a` | Preserve flat card content and existing learner-result state | Scope correction and 4 | Implemented | Repository round-trip and session recovery tests |
| `S17`–`S24` | Canonical lemma/POS/sense/paradigm identity, explicit variants/register, applicability, analytic roles, immutable publication | 4 and 5 | Implemented | Shared DB uniqueness/trigger/concurrency tests |
| `S31`, `S32`, `S32a` | PromptSpec/schema/model/runtime fingerprints; task role; typed attempt outcome; lifecycle state | 3 | Implemented | Service migration/bootstrap and repository/CAS tests |
| `P12`–`P17` | Typed signed lexical proposal, complete candidate validation, applicability, PromptSpec checkpoint identity | 3–5 | Implemented structurally; independent linguistic gold pending | Runtime metadata/checkpoint/recovery tests |
| `P18`–`P23` | PromptSpec-keyed card work, fresh generator/validator attempts, typed rejection/outcome evidence | 3 and 4 | Implemented | Work acquisition/finalization/retry integration tests |
| `C5`–`C10` | Persist exact PromptSpec identity in checkpoints and retain clean work/stage/trace linkage in flow evidence | 3 | Implemented | Service repo and observability integration tests |
| `C11`–`C15a`, `C23` | Best-effort production trace capture plus mandatory one-to-one attempt/trace/thread evidence for live acceptance, with fingerprints, clean response ownership, lifecycle, and tool attestations | 3 | Implemented; current shared-v11/two-note success path recorded live | Trace sink/index/audit tests plus 36/36 audited Codex attempts in run `20260826_163841_27243`; all attempts are distinct and production-archived |
| `LT8`–`LT10a`, `LT13`–`LT16`, `LT20`, `LT29`, `LT31` | Codex-only prompt-eval tier, exact task/thread/tool/forbidden-provider attestation, and an exact operator-approved scope per run | 3 and 7 | Implemented; current complete Codex LLM scope accepted | Run `20260826_163841_27243`; 8/8 nodeids, healthy schema-10 service/schema-11 shared artifacts, 36 clean attempts, and zero forbidden-provider traffic; no future-scope authorization inferred |

## Transition rules

1. A clause changes from current behavior to target behavior only with its code
   and direct tests.
2. If implementation changes an ADR assumption, the ADR, this matrix, the plan
   session row, code, tests, and affected contract change together.
3. Google/Vertex/direct OpenAI/TTS clauses remain documented for existing
   optional surfaces, but they are outside the allowed live execution scope.
   Offline adapter conformance does not claim external-provider compatibility;
   that requires a new provider-specific approval and accepted live evidence.
4. Optional qualified human reviews may promote fixtures to human gold. They do
   not block source-backed correction of demonstrable prompt defects or
   provider-free compatibility work.
