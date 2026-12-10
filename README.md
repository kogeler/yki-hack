# YKI Hack Bot

YKI Hack is a Telegram bot for Russian-speaking learners of Finnish. It
supports practical everyday Finnish and YKI preparation, shared background
content generation, spaced review, speech synthesis, and corpus-aware word-form
selection.

## Start here

- [Documentation hub](doc/README.md) — choose documentation by task or audience.
- [Learner guide](doc/user/README.md) — modes, lessons, reviews, and Telegram commands.
- [Developer guide](doc/development/guide.md) — setup, local development, testing, and command reference.
- [Operator runbooks](doc/runbooks/README.md) — live tests, deployment, diagnostics, and rollout procedures.
- [Architecture and decisions](doc/design/README.md) — system design, ADRs, and linguistic design notes.
- [Normative contracts](doc/contracts/README.md) — authoritative behavioral and storage boundaries.

## Quick start

```bash
make bootstrap
cp .env.example .env
# Set Telegram, access-list, and OpenAI TTS values before starting the full bot.
${EDITOR:-vi} .env
.venv/bin/python -m yki
```

Before changing the repository, agents must read [AGENTS.md](AGENTS.md).
