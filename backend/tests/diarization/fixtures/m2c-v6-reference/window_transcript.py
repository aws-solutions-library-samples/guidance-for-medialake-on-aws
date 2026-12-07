#!/usr/bin/env python3
"""Clip a final_transcript.json to a time window, preserving the document's shape.

Exists because the m2cv6 reference run TRUNCATED: its VAD found speech to 62.4 s and its
whisper/align/split step produced transcript only to 31.3 s of a 65 s clip. Comparing the
full documents therefore measures m2cv6's truncation rather than any disagreement about
speakers, which is exactly the confusion `diarization_parity.py` warns about — it would
read as a WER above 1.0 and gate the speaker figures for the wrong reason.

Clipping BOTH sides to the window m2cv6 actually covered is the only comparison on this
clip that means anything. It is a narrower claim, and it is stated as one.

usage: window_transcript.py <in.json> <out.json> <start_sec> <end_sec>
"""

from __future__ import annotations

import json
import pathlib
import sys


def main() -> int:
    source, destination, start, end = (
        sys.argv[1],
        sys.argv[2],
        float(sys.argv[3]),
        float(sys.argv[4]),
    )
    d = json.loads(pathlib.Path(source).read_text(encoding="utf-8"))

    # A sentence is kept when it lies wholly inside the window. Partial sentences are
    # dropped rather than clipped: half a sentence's text against its full time range
    # would inflate the word error rate on both sides for no reason.
    sentences = [s for s in d.get("sentences", []) if s["start"] >= start and s["end"] <= end]
    kept_ids = {s.get("id") for s in sentences}
    words = [w for w in d.get("words", []) if w["start"] >= start and w["end"] <= end]

    d["sentences"] = sentences
    d["words"] = words
    d["num_sentences"] = len(sentences)
    # Recount speakers over the retained sentences only, and do NOT count the unlabelled
    # ones: an empty `speaker_id` is a sentence whose cluster was dissolved, not a person.
    d["num_global_speakers"] = len({s.get("speaker_id") for s in sentences if s.get("speaker_id")})
    d["audio_duration_sec"] = round(end - start, 3)

    pathlib.Path(destination).write_text(json.dumps(d, indent=1), encoding="utf-8")
    print(
        f"{source} -> {destination}: {len(sentences)} sentences, {len(words)} words, "
        f"{d['num_global_speakers']} speakers in [{start}, {end}]"
        + (
            f" (dropped ids outside: {len(d.get('sentences', [])) - len(kept_ids)})"
            if False
            else ""
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
