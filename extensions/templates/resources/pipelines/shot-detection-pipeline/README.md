# Shot Detection — Video

Detects camera-shot boundaries in a video using DINOv2 embeddings and publishes the 'video.shots' lane: cuts, fades and dissolves, sync-pop and flash-frame marks, shot types (content/black/static) and recurrence groups. Extracts its own 4 fps frame grid with ffmpeg — the rate every detection threshold was calibrated at — and fans that extraction out over windows, so there is no asset-length ceiling. Requires shots.enabled and onnx.enabled.
