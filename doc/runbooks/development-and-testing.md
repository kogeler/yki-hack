# Development and offline-testing runbook

The canonical setup and command sequence is in the
[developer guide](../development/guide.md#quick-start). Agent-specific pytest,
xdist, naming, and lint rules are in the
[agent handbook](../agents/handbook.md#7-offline-tests-and-linting).

Default offline acceptance:

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/ruff check src/ tests/
.venv/bin/ruff format --check src/ tests/
```

Provider-free prompt checks are `make prompt-inventory` and
`make prompt-eval-offline`. They do not authorize or replace live acceptance.
