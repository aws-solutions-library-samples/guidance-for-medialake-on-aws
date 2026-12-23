# Align Words (Collect Windows)

Gathers every batch's finished wav2vec2 forced alignment after a map-items fan-out of Submit Alignment Window and emits the timed word list the sentence splitter consumes, with the same outputs as Align Words.

## Too little speech to align

The step ends empty with `no_speech: true` instead of failing when ASR word-probability coverage (aligned words that picked up a Whisper probability, divided by the aligned words that have a join key and that Whisper scored) is under `minimumAsrProbabilityCoverage` (0.9) and fewer than `tooLittleSpeechWords` (100) words were joinable.

Why 100: the 0.9 floor allows the handful of tokenisation disagreements per document that the coverage constant calls normal, and at ten of them any document under 100 words is already below 90%, so under 100 words a missed floor cannot tell too little speech from a broken join. At a typical 150 words a minute, 100 words is about 40 seconds of speech: a file with 30 seconds of sung or shouted words over music (about 75 words) ends empty, and a 45-second spoken clip (about 110 words) whose join misses the floor still fails. A short real clip under 100 words whose join fails therefore ends empty rather than failing.
