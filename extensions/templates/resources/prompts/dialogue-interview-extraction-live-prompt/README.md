# Dialogue Interview Extraction (Live)

Partitions the unsettled tail of a live hour's diarized transcript into consecutive,
subject-based segments: every cue in exactly one segment, each with a kind (interview,
monologue, programme_frame, clip, non_speech), participants for conversational segments,
spoken locations and IPTC Media Topic categories.

The rules are [`dialogue-interview-extraction-prompt`](../dialogue-interview-extraction-prompt/README.md)
1.0.0's. `live-hour-interviews-incremental` calls it once per transcript commit of a live
hour, on the tail that may still change, so the prompt adds:

- **`settled_segments`**: segments earlier calls fixed, as facts the model must not move.
- **`hour_speakers`**: names already found for a `speaker_id` earlier in the hour, so a
  speaker named in an earlier window keeps the name.
- **`open`** on every segment: true only on a last segment whose subject may continue
  past the newest cue.
- **`speaker_map`** (optional): which hour speaker a new window's speaker is, for the
  pipeline's no-voiceprint mode.

**Placeholder answers fail validation.** `start_time` and `end_time` are exactly 12
characters (`hh:mm:ss.sss`), `subject` is at least 3 characters and `boundary_reason` at
least 6. On live input, at reasoning effort low, the model sometimes writes the smallest
object the schema allows: one segment with `"x"` in every field. The shared prompt's
`minLength: 1` accepted that, so the Models Service's repair retry never ran. Here the
service's validator rejects it and repairs it inside the same job; `guard-partition-output`
stays as the backstop.

**Cue ids.** The pipeline sends every cue with an integer `id` (its position in the
transcript sent), so the evidence ids in the answer name a cue.

It is a separate prompt, not a new version of the shared one, because a tenant keeps one
copy of each shared resource: a new shared version would change the VoD pipelines'
partition too. Keep the partition rules of the two prompts in step.

**Stories (3.0.0).** The `open_stories` slot (in the uncached task segment, next to
`settled_segments`) lists the source's open stories near the tail. Every segment returns a
required `story` claim (`decision` continues / new / none, `story_key`, `title`, `evidence`,
`evidence_note`, `key_people`, `key_organizations`, `key_locations`; every key present,
nulls and empty lists for `none`), and every participant a required `side` (`host` or
`guest`). `reconcile-live-partition` 1.5.0 checks each claim against the story's key
entities and a time gap before it accepts it; the guest start comes from the first `guest`
cue.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 1 cache boundary; ~7819 estimated tokens with placeholder values; inline output schema.
- message 1 `system`: 1 text part(s), 16805 chars
- message 2 `user`: 2 text part(s), 14464 chars; 1 cache boundary
<!-- ir-shape:end -->
