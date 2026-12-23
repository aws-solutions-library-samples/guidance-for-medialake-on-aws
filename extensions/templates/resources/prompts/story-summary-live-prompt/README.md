# Story Summary (Live)

Writes the summary of one live news story: two to five sentences on what the story is, who it
is about and how it developed across its parts. A story is the set of interviews and
monologues of a live source that follow one subject, possibly across hours
(`live-hour-interviews-incremental` 1.6.0).

- **Input.** `title` (the story's title), `parts` (JSON, in time order: the newest 40 as
  `{kind, startAt, name, guests, summary, excerpt}`, earlier ones as `{kind, startAt, name}`)
  and `key_entities` (JSON, names by kind).
- **Output.** `{summary}`, 80–1,200 characters.
- **When.** `summarize-live-interview` 1.1.0 calls it when a story gains parts and when it
  goes final. Every segment is `cacheable: false`, as in
  [`interview-summary-live-prompt`](../interview-summary-live-prompt/README.md) 1.0.1.

Only what the parts say goes into the answer: no outside background, and people are named
only when they appear in the parts or the key entities.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 0 cache boundaries; ~836 estimated tokens with placeholder values; inline output schema.
- message 1 `system`: 1 text part(s), 2337 chars
- message 2 `user`: 2 text part(s), 1001 chars
<!-- ir-shape:end -->
