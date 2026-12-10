# Learner guide

YKI Hack teaches Finnish to Russian-speaking learners through short bilingual
dialogues, concise grammar notes, retrieval exercises, and spaced review.

## Typical flow

1. Send `/start` and choose `yki` or `real_life` with `/mode`.
2. Select themes with `/topics`.
3. Start new material with `/lesson`.
4. Use `/review`, `/review_day`, `/review_week`, `/review_month`, or
   `/review_all` for revision.
5. Adjust pronunciation playback with `/tts_speed` and inspect progress with
   `/stats`.

`yki` focuses on practical standard Finnish used in the exam. `real_life`
allows context-appropriate everyday Finnish. Lessons use the same established
dialogue and answer flow in both modes; mode changes content selection, not the
Telegram interaction model.

For an ordinary trusted learner, saving topics can start finite background
preparation of the first shared cards before `/lesson`. The bot still sends no
unsolicited lesson: prepared content is shown only after the learner starts one.

## Grammar notes

`/grammar_notes` changes the note shown between the dialogue and exercise:

- `standard` is the default and shows the Finnish initial form plus a KPT marker when
  the paradigm has consonant gradation; it names the concrete alternation when
  that alternation is visible in the card form;
- `advanced` shows the initial form, contextual Russian meaning, and only a KPT
  presence marker (never the exact alternation). It adds verb rection with an
  example only when an established rection exists, up to four genuinely common
  same-root noun words only when they can be identified safely, adjective
  comparison, and a standard-Finnish equivalent for a spoken keyword or form in
  `real_life` mode;
- `off` omits the grammar-note phase completely.

The choice is personal and durable. It changes only presentation; cards,
progress, review scheduling, and audio identity stay the same.

## Commands

| Command | Purpose |
|---|---|
| `/start` | Start onboarding and check access. |
| `/mode` | Choose YKI or real-life mode. |
| `/topics` | Select topic categories and subtopics. |
| `/lesson` | Start a lesson. `/session` and `/learn` are compatibility aliases. |
| `/review` | Review cards created today. |
| `/review_day` | Review cards created today, like `/review`. |
| `/review_week` | Review cards from the last seven days. |
| `/review_month` | Review cards from the last 30 days. |
| `/review_all` | Review all cards. |
| `/tts_speed` | Select speech speed. |
| `/grammar_notes` | Choose off, standard, or advanced grammar notes. |
| `/stats` | Show learning statistics. |
| `/help` | Show the in-bot Russian help guide. |
| `/stop_lesson` | Finish the current lesson. `/cancel` is an alias. |
| `/reset` | Confirm deletion of personal learning data and cached audio. |

Reset does not erase append-only raw LLM trace files. If provider lifecycle
cleanup cannot be completed safely, the bot reports partial cleanup alongside
the already-completed personal database reset instead of claiming full cleanup.

## Restricted access

Some admitted learners may be placed on the restricted generation list. Ready
shared cards and every review command remain available without a generation
quota. When a lesson actually reaches unavailable new content, the bot may
admit a bounded number of new-generation triggers in a rolling 24-hour window.
After the configured limit is reached, the bot explains the temporary limit in
Russian and reports when another trigger can be admitted; selecting a topic by
itself does not spend a quota slot.

The normative interaction behavior is documented in the
[learner-flow contract](../contracts/learner-flow.md).
