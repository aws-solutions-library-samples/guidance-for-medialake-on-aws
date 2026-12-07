# Search intent router (Qwen2.5 0.5B)

Routes a search query to visual, audio, transcription and metadata weights with a LoRA-tuned Qwen2.5 0.5B, Q5_K_M GGUF on CPU in Lambda.

Runs on the trusted `lambda-container` driver, served by the `intent-router` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
