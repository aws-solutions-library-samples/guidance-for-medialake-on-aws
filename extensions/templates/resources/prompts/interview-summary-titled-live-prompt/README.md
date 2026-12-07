# Interview Summary And Title (Live)

Writes the description and the title of one finished live interview from its whole
transcript (ad breaks cut out).

- **Input.** The slots of [`interview-summary-live-prompt`](../interview-summary-live-prompt/README.md)
  1.0.1: `transcript`, `participants`, `organizations`, `topics`, `locations`, `subject`,
  `start_time` and `end_time`.
- **Output.** `{description, title, participants}`: two to four sentences (200–1,200
  characters), a sentence-case title of 10–120 characters that covers the whole
  interview, and one sentence (60–400 characters) per named participant.
- **When.** `summarize-live-interview` 1.3.0 calls it once per interview when the
  interview becomes final, and renames the interview to the title. Every segment is
  `cacheable: false`.

It is a prompt of its own, not a new version of `interview-summary-live-prompt`:
`summarize-live-interview` 1.2.0 refuses an answer with a key it does not know, and other
pipelines still call that prompt with it.
