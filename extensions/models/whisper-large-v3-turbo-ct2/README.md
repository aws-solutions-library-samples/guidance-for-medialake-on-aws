# Whisper large-v3-turbo (CTranslate2)

Whisper large-v3-turbo with faster-whisper on CTranslate2 int8 in Lambda, exported in the staging build from the pinned OpenAI weights.

Runs on the trusted `lambda-container` driver, served by the `ct2-asr` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
