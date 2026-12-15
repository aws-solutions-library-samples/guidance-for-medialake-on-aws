# SeedVR2 Serving

The serving image of the `seedvr-async` profile: ByteDance's SeedVR2 (3B, 7B or 7B sharp) one-step video and image
super-resolution on a SageMaker async GPU endpoint (`ml.g6e.xlarge` by default; `ml.g5.2xlarge`
is the second pool). AWS's PyTorch inference DLC, pinned by digest, with a hash-locked package
set and an entrypoint that verifies the staged bundle against `MEDIALAKE_BUNDLE_DIGEST` before
loading anything.

| Input | Output |
|---|---|
| `video-upscale`: an MP4 (any FFmpeg-readable clip) in S3 | H.264 MP4 at the input's frame rate, with the input's audio (AAC, MP3, Opus, AC-3 and E-AC-3 are copied, any other codec is transcoded to AAC; cut at the video's end; `hasAudio` in `result.json`) |
| `image-upscale`: a PNG/JPEG/WebP image in S3 | PNG |

The target is `options.resolution` (short side in pixels, 64 to 2160) or `options.scale` (1 to
4); never both. The clip is only ever enlarged (a target below the input is refused, and so is
more than 4x). `options.maxResolution` caps the long side; `options.seed` (default 42) and
`options.colorFix` (`wavelet` default, `adain`, `none`) are the only other options.

## Contract

SageMaker async calls `/invocations` with `video.upscale-request.v1`:

```json
{
  "schema": "video.upscale-request.v1",
  "jobId": "…",
  "input": {"task": "video-upscale", "videoUri": "s3://<bucket>/<async-input prefix>/source"},
  "options": {"scale": 2, "seed": 42, "colorFix": "wavelet"},
  "output": {"resultPrefix": "s3://<bucket>/<result prefix>/"}
}
```

(`image-upscale` takes `input.imageUri` instead of `videoUri`.) It writes
`<resultPrefix>/output.mp4` or `output.png` and `<resultPrefix>/result.json`
(`video.upscale-result.v1`): the input and output sizes, frame count, frame rate and duration,
the output's URI, size and SHA-256, the seed, `batches`, `computeSeconds` (the model's own time,
which the job is priced on at the instance's hourly rate), the `hardware` that ran it and the
image provenance. The worker's contract adapter (`backend/src/models/infra/profiles/seedvr-async.ts`)
validates that file as untrusted before reading the output.

## Limits (checked before the GPU is used; the adapter and a test pin the same numbers)

| Limit | Value |
|---|---|
| Frames per clip | 240 |
| Input frame size (video) | 1920 x 1080 pixels; images up to 4096 x 4096 |
| Output frame | at most 3840 x 2160, long side at most 3840 |
| Output pixels over the whole clip | 240 x 1920 x 1080 (about 5e8) |
| Input size | 200 MB video, 30 MB image |
| Output size | 200 MB |
| Frame rate | up to 60 |

## Where the model code comes from

`src/seedvr2/` is a verbatim copy of 51 modules of
[`numz/ComfyUI-SeedVR2_VideoUpscaler`](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler)
at commit `f7362118d67db1045f4374428a0f5c814c7d0b7a` (Apache-2.0, derived from
[ByteDance-Seed/SeedVR](https://github.com/ByteDance-Seed/SeedVR), Apache-2.0; the licence is in
`LICENSE-seedvr2`, and the files keep their ByteDance headers). `UPSTREAM.json` lists every file
with its SHA-256 and its upstream original's. It is the import closure of the 3B and 7B DiTs, the video
VAE, the sampler, the resize transforms and the colour fix; a test scans it for file, network,
process, pickle and import-by-name use and finds none. Two upstream modules the closure would pull
in (`optimization/memory_manager.py`, `optimization/compatibility.py`, 87 KB of device handling,
GGUF and flash/sage attention) are replaced by two small hand-written ones.

To update it, run `python3 scripts/model_runtime/vendor_seedvr2.py <upstream checkout>` after
changing the pin in that script, and review the diff. Nothing downloads code at build or run time.

`src/seedvr_pipeline.py` is Media Lake's own replacement for upstream's ComfyUI orchestration:
batches of `4n + 1` frames with a 2-frame cross-faded overlap, resize, one DiT step, VAE decode,
wavelet colour correction. `src/seedvr_config.py` holds the 3B, 7B and VAE settings as Python (upstream
builds them from YAML with `eval` and an import by name); a test compares them with the vendored
YAML.

## Where the weights come from

The catalog installs two files from `Comfy-Org/SeedVR2` (Apache-2.0, ungated, Hub scan clean):
`diffusion_models/seedvr2_3b_fp16.safetensors` and `vae/ema_vae_fp16.safetensors`. They are
safetensors, so nothing is unpickled. The official repository ships the two text embeddings as
pickles (`pos_emb.pt`, `neg_emb.pt`); the Comfy-Org DiT file already holds them as the
`positive_conditioning` and `negative_conditioning` bf16 tensors, so no conversion step exists and
the pickles are never staged. `scripts/model_runtime/verify_seedvr2_weights.py` shows that the
files equal ByteDance's, bit for bit after the float16 cast (see `PROVENANCE.md`).

## What was and was not run

On 2026-12-11 the real checkpoints ran through this pipeline on CPU (96 x 96 image to 192 x 192):
the result is a sharp, correct enlargement. The same code ran on tiny random weights on PyTorch
2.6.0 CPU, the DLC's version, in `tests/test_pipeline.py`. **Not run:** a GPU, so speed, memory per
batch and quality at 1080p are unmeasured; the first live job is the check.
