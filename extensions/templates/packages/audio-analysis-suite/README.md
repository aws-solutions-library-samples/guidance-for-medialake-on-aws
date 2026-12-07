# Audio Analysis Suite

Installs the audio analysis that runs on every new asset without a manual step or a model provider to onboard. The **Analysis Audio Pipeline** makes the asset's analysis WAV — 48 kHz, 16-bit, stereo PCM, purpose `analysis/audio` — once, when the default video, default audio or RED pipeline registers the asset's audio proxy; it can also be started by hand, singly or in bulk, for assets ingested before the suite was installed. **Transcription & Diarization** starts when that WAV is registered (or by hand, for example to repeat a failed run), makes its 16 kHz speech copy from it, and writes the `text/transcript` and `text/caption` representations, the `audio.speaker-turns` lane and the `speech.diarization` summary.

Every audio analysis reads the same WAV and none makes its own, so the paid AudioShake analyses — music compliance, lyrics alignment, speaker turns, dialogue/music/effects — run on it when you start them; they stay manual and install with their own packages or on their own. Installing this suite stores a WAV for every new audio or video asset, about 0.69 GB per hour of media.

## Prerequisites

Transcription & Diarization calls five self-hosted models: `pyannote-segmentation-3-0-onnx`, `whisper-large-v3-turbo-ct2`, `wav2vec2-align-en-onnx`, `sat-3l-sm-onnx` and `wespeaker-voxceleb-resnet34-lm-onnx`. Install them from **AI Models > Self-hosted > Media Lake models** before the first run. The package declares them (`model_requirements`), so the import plan says which are missing; importing does not install them.
