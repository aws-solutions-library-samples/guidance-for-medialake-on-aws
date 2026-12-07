# CTranslate2 ASR

Whisper speech recognition on CTranslate2 through faster-whisper — the decoder m2cv6 runs, at the versions m2cv6 runs — with m2cv6's batch composition: 0.5 s of digital silence after every speech group, groups packed to 28 s, one `transcribe` call per batch with `word_timestamps` on and every other option at faster-whisper's default, and each word assigned back to its group by its start with soft boundaries.

It is a second decoder beside `onnx-asr`, not a replacement. The request (`audioUri`, `language`, `translate`, `regions`, `beamSize`, `initialPrompt`) and the `audio.transcription-result.v1` response are the same, so a pipeline switches between them by changing `transcribe-window`'s `model` and nothing else — which is what lets the two run side by side on the same assets.

Contains no model. The CTranslate2 directory (`model.bin`, `config.json`, `vocabulary.json`, `tokenizer.json`, `preprocessor_config.json`) arrives as `CT2_MODEL_BUNDLE` from the audio-model registry and is fetched to `/tmp` on cold start and verified there. For `whisper-large-v3-turbo-ct2` the model is converted in each deployment's artifact build from `openai/whisper-large-v3-turbo` at a pinned revision, and that conversion is byte-identical to the one m2cv6 ships. `CT2_COMPUTE_TYPE` (default `int8`) can be changed on a function to price other compute types without an image rebuild.
