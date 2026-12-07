# Lyrics — Full Mix Suite

Transcribes an asset's sung lyrics with Whisper turbo reading the full mix rather than a separated vocal stem, and marks the song's sections. Installs four things together: the Lyrics — Full Mix, No Source Separation (Whisper turbo) pipeline, the Analysis Audio Pipeline that makes the WAV it reads, and the two timeline lanes it writes, Lyrics (`audio.lyrics`, one span per transcribed line) and Song Structure (`audio.song-structure`, one span per intro, verse, chorus and so on). Install this rather than the pipeline on its own: neither lane is seeded on a deployment, and the pipeline imported alone arrives without them, so its run fails at Write Song Structure Lane after separation and structure analysis have already run.

The pipeline reads the asset's analysis WAV (`analysis/audio`) and makes none. The Analysis Audio Pipeline makes it once per asset, by itself when the asset's audio proxy is registered or by hand for assets ingested earlier, so installing the suite stores a WAV for every new audio or video asset (about 0.69 GB per hour of media).

Separation (`internal/demucs-htdemucs`), structure analysis (`internal/allin1-structure`) and Whisper turbo (`internal/whisper-large-v3-turbo-onnx`) must be enabled in the deployment's audio models. Start the pipeline by hand on a music asset; it transcribes in English.
