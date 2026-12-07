# Segment VAD Chunk

Runs speaker segmentation (VAD) over ONE fixed chunk of a long asset — submits its own async Models job and polls for it, so N chunks run concurrently as N Map iterations and the pipeline pays the slowest chunk rather than the sum. This is the worker of Media2Cloud V6's 'Map VAD processing': m2cv6 cuts the asset into fixed_chunk_size_secs (720) exact-boundary chunks and one VAD invocation handles each, so no asset depends on a single segmentation call finishing. It exists as one node rather than reusing Submit Speaker Segmentation -> Wait For Async Job -> Collect Speaker Segmentation because Map Items' processor is a single Lambda-backed node and that chain is three nodes across an async boundary. Emits regions in CHUNK-LOCAL time plus the offset the image actually cropped at; Collect Speaker Segmentation folds the chunks, rebases them, and does the speech-group merge across the boundaries.

## Inputs

- `chunk` — any. Plan Time Windows' output, whose 'items' hold this iteration's chunk. Exactly one chunk per invocation — this node reports a single chunk offset, so a chunk list of more than one would make the fold stack them. The audio is NOT read from here (a chunk carries a timeline, not a file), so audioUri must be configured.

## Outputs

- `regions` — any. speech_regions and overlap_regions in CHUNK-LOCAL time, plus chunk_start_sec (where this chunk's frame 0 sits in the asset, from the sample index the image cropped at), frame_duration_sec, num_frames, and the job id and wait. Collect Speaker Segmentation reads exactly these keys when folding a map manifest.

Runs as `lambda`.
