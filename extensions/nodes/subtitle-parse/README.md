# Parse & Validate Subtitles

Parses a delivered subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc, smi, ass, ssa, sub) into normalized cues with speakers preserved (WebVTT <v> voices, TTML/ITT ttm:agent, SSA Name, NAME: prefixes), validates them (overlaps, non-positive durations, out-of-order cues, empty cues, reading speed, duplicates) into an honest report, and emits segment-write items for the text.subtitles lane plus a normalized WebVTT intermediate for the video player. Validation findings never fail the node.
