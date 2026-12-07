# Transcribe Windows (Collect)

Gathers every window's finished transcription after a map-items fan-out of transcribe-window-submit: reads each chunk's job id off the map manifest, fetches the completed job from the Models Service, and emits all windows' cues as one series in asset time — shaped exactly like a Models job's own output so transcribe-speech treats a windowed asset like a short one.
