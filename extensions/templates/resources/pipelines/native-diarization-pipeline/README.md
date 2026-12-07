# Transcription & Diarization

The standalone resource has the id `native-diarization-pipeline`. It transcribes and diarizes audio or video inside Media Lake from the asset's analysis WAV: it starts when `analysis/audio` is first registered on the asset — which the Analysis Audio Pipeline does after the default pipeline has made the audio proxy — or by hand from the run picker (for an asset that already had a WAV, or to repeat a failed run; an asset without a WAV fails at the first step). It makes its 16 kHz mono speech copy (`analysis/speech`) from that WAV instead of decoding the original again. Install it with the Analysis Audio Pipeline; every package that carries it includes that pipeline. Transcription fans out over task-token windows, and the run writes the speaker-turn lane and the voice index.

A successful run registers two durable, managed text representations on the asset before writing the final `speech.diarization` summary:

- `text/caption`: an interoperable WebVTT playback projection with voice spans.
- `text/transcript`: the rich JSON document containing sentences, words, speakers, timing, and confidence.

Both use deterministic representation ids and content-addressed Derived keys. Their bounded representation-version embedded metadata links the siblings and records summary counts and provenance; full cues and words remain in the files.
