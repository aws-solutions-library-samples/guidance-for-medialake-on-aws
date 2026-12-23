# Dialogue Interview Extraction

Extracts every interview from a diarized transcript, where an interview is any exchange between two or more speakers — no sub-typing and no interviewer/interviewee determination. Reports participants, spoken locations, and topics constrained to the IPTC Media Topic top level, each with a detailed description.

A speaker_id is one voice for the whole programme, so once any cue identifies it, it carries that name in every segment it takes part in. merge-onscreen-names carries a speaker id's name across the asset without relying on this rule.

Cues carry no id, so a name's evidence is name_evidence_start_time, the start_time of a cue containing it, and a spoken name is never dropped for want of evidence (the deprecated *_evidence_sentence_id fields stay, always 0 or null). Each segment carries mentioned_organizations (companies and brands named in speech; companies never enter the people lists). Segmentation rules: no catch-all segment, an explicit turn opens a segment, a recorded interview of two or more voices is an interview and a one-voice excerpt a clip, a further angle put to the same guest stays in its segment, every speaker_id with a cue in an interview segment is a participant and an announced person without a cue is a mention, and a presenter's named hand-over to a correspondent who answers in the next cue and reports alone makes both stretches interviews. With Claude Sonnet 5.5 it needs reasoning effort medium to return names (news-interview-lower-third-routed-pipeline sets it). The prompt is tenant-wide through alias latest, so every pipeline that reads it gets the installed version.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 1 cache boundary; ~6700 estimated tokens with placeholder values; inline output schema.
- message 1 `system`: 1 text part(s), 15665 chars
- message 2 `user`: 2 text part(s), 11131 chars; 1 cache boundary
<!-- ir-shape:end -->
