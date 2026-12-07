# Voice Identity — Audio/Video

Names the speakers in an asset from evidence in its own transcript and publishes 'audio.speaker-turns' with a canonical personId on each turn. Transcribes with speaker diarization, extracts self-introductions and by-name addresses with a prompt, resolves recurring speakers, and joins the result onto the turn lane. No voiceprint and no voice collection — binding is evidence-based. REQUIRES a transcription model that diarizes; a chunk-shaped endpoint such as wizper returns no speaker labels and the lane will be empty. Check 'transcribe.output.diarized'.
