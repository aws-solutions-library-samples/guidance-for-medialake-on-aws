# Default Subtitle Pipeline

Ingests any subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc, smi, ass, ssa, sub) from any connector. Parses and validates it into normalized cues with speakers preserved, writes them to the text.subtitles segment lane, writes the subtitle.summary metadata block (validation status, counts, findings), registers a normalized WebVTT caption track (text/caption) for the video player, and registers the verbatim viewing proxy plus a rendered thumbnail for cards. Validation findings (overlaps, reading speed, unplayable cues) are reported, never fatal.
