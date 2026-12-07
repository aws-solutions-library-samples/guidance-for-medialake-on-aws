# Separate Speaker Channels

Writes one audio file per diarized speaker — the SAME DURATION as the source, carrying that speaker's audio where they speak and silence everywhere else — plus a speaker_manifest.json side-car. This is m2cv6's 'Separate speaker channels' state. Aligned rather than concatenated on purpose: every output shares the source's clock, so the transcript, the WebVTT and the speakers side-car remain valid for it, where a concatenated channel would invalidate every timecode already published about the asset. Adjacent sentences from one speaker are merged across gaps up to mergeGapSeconds (m2cv6's 0.5) so a continuous utterance is not chopped into fragments by breaths, and each segment edge gets a short fade (m2cv6's 10 ms) because a hard cut from silence is audible as a click on every boundary. Reads labelled rows from Cluster Speakers — times and labels, no text — so it can run in parallel with transcript assembly. An unlabelled sentence appears in NO channel: its speaker is genuinely unknown, and attributing it would put one person's voice in another's file.

## Inputs

- `labels` (required) — any. Cluster Speakers' output: rows of {id, start, end, speaker_id}. Read for times and labels only.

## Outputs

- `channels` — audio. {channel_mode, num_speakers, output_bucket, speaker_manifest_key, speakers{speakerId: {wav_key, num_sentences, num_segments, total_speech_sec}}, source_audio_uri}. Total on both the success and the nothing-to-separate paths.
- `failure` — any. Failure.

Runs as `lambda`.
