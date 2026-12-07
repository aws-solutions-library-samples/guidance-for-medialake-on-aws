# Prepare Video Embedding Segments

Plans time-range-native model input for long-form video embedding (Playback spec section 7). Emits logical range descriptors with GLOBAL source time offsets, each bounded by the model's maximum input duration — it never creates physical clips. Also validates segment coverage on the way back (gaps, duplicate canonical windows, model/version mismatch, invalid source-time coverage) via the validate phase.
