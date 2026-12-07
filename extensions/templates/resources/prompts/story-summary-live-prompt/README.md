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
