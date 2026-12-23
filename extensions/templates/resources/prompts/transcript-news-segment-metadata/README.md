# Transcript News Segment Metadata

The transcript method for the news lanes. A text model (Claude) reads a diarized
transcript and returns three timelines into the same fields as the Pegasus method:

| Timeline | Lane block | Coverage |
|---|---|---|
| `news_story` | `editorial.stories` | partition |
| `interview` | `editorial.interviews` | sparse |
| `speaker_turn` | `editorial.speakers` | sparse |

`outputContract.timeSource: transcript_cues` makes the Prompt Service generate the
timeline list, each coverage rule, the rule that every boundary is a cue time, and the
answer schema. Fields that need the picture (on-screen text, presence, who else is
visible) are not guided, so they are not asked for.

Speaker identity comes only from what is said: `speaker_id` is an anonymous diarization
label, and a name is taken from an introduction, an address or a self-identification.

Used by `transcript-news-segment-metadata-pipeline`.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 1 cache boundary; ~1554 estimated tokens with placeholder values; schema derived from the definitions.
- message 1 `system`: 1 text part(s), 980 chars
- message 2 `user`: 2 text part(s), 5230 chars; 1 cache boundary
<!-- ir-shape:end -->
