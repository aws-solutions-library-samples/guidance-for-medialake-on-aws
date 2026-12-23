# Interview Summary (Live)

Writes the description of one finished live interview from its transcript: two to four
substantive sentences for the interview's page, and one standalone sentence per named
participant for that person's page.

The partition prompt ([`dialogue-interview-extraction-live-prompt`](../dialogue-interview-extraction-live-prompt/README.md))
keeps its prose short on purpose: its `boundary_reason` is one clause, because every
extra sentence there is budget not spent on the next segment. That clause was all a live
interview's description said. This prompt is the separate step that writes the real one
(user, option 2): `summarize-live-interview` calls it once per interview,
when the interview becomes final, never on the unsettled tail.

- **Input.** `transcript` (required) holds the interview's cues as JSON, each
  `{start_time, speaker, text}`, with the ad breaks already cut out. The speaker is
  `Name (role, affiliation)` when the hour identified them, else `Unidentified speaker H_k`.
  `participants`, `organizations`, `topics`, `locations`, `subject`, `start_time` and
  `end_time` carry what the partition found, as strings (JSON where structured).
- **Output.** `description` (200–1200 characters: who was interviewed and their role,
  what they argued, the notable claims, numbers or news) and `participants`, one
  `{speaker_id, name, summary}` per named participant, the summary 60–400 characters.
- **Placeholder answers fail validation.** The lengths refuse `"N/A"` or a one-line
  answer, so the Models Service's repair retry runs inside the same job.
  `summarize-live-interview` adds the checks a schema cannot make (two to four sentences,
  no placeholder text, not a restatement of the subject, a sentence for every named
  participant) and retries once at a higher reasoning effort.

Only what the transcript says goes into the answer: no outside background, no guessed
role, and claims are attributed rather than judged.

## 1.0.1: no prompt caching

1.0.1 turns prompt caching off on every segment (`cacheable: false`). The node makes one
call per interview and no later call reads the cached prefix back, so with caching on
every summary paid the cache-write rate on its whole input (about 3,900 to 4,900 tokens
per call on a test deployment) and none of the measured calls read the cache. Off, the summary's
input costs about 20% less. The text, the slots and the output contract are 1.0.0's.
Only this prompt changed: every other prompt keeps its caching setting.

Live only. The VoD prompt (`dialogue-interview-extraction-prompt`) and the VoD pipelines
are unchanged.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 0 cache boundaries; ~1519 estimated tokens with placeholder values; inline output schema.
- message 1 `system`: 1 text part(s), 3605 chars
- message 2 `user`: 2 text part(s), 2465 chars
<!-- ir-shape:end -->
