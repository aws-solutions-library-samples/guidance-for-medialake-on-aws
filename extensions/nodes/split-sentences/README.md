# Split Sentences

Reads a finished SaT job and turns its character spans into TIMED sentences — the unit everything downstream works in: one voiceprint per sentence, one speaker label per sentence, one row per sentence in the transcript. That the unit is the sentence is not a guess: Media2Cloud V6's observed run trimmed 7 outliers from 263 sentences, and floor(263 x 0.03) = 7 matches its 97th percentile exactly. A sentence's time comes from the first and last ASR word its character span overlaps, never from interpolating the offset across the duration — speech rate varies and silence occupies time but no characters. Rebuilds the submitted string from the word list and REFUSES to continue if the digest differs, because character offsets are meaningless without the exact string they index and a changed word list would give every sentence a slightly wrong time with nothing raising.

## Inputs

- `job` — any. The resumed Wait For Async Job payload, plus the ASR word list the offsets index.

## Outputs

- `output` — any. sentences with start, end, text and word_id_range, plus any span no word anchored. Consumed by Submit Voiceprints.

Runs as `lambda`.
