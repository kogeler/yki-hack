# Live-testing runbook

The executable launch, monitoring, evidence-collection, cleanup, and failure
diagnosis procedures are maintained in the
[agent handbook](../agents/handbook.md#8-live-test-runbook). Reusable diagnostic
commands are in its
[Live-Test Process and Batch Jobs](../agents/handbook.md#live-test-process-and-batch-jobs)
section.

Before any live execution:

1. Obtain explicit authorization for the exact provider and nodeid scope.
2. Read the [live-testing contract](../contracts/live-testing.md).
3. Use the universal `make live` entrypoint documented in the handbook.
4. Preserve and audit the generated artifacts before deciding on a rerun.

This page is intentionally a routing runbook rather than a second copy of the
commands. The handbook is the operational source; the contract is the
acceptance authority.
