#!/usr/bin/env bash
#
# Install the hash-locked diffusers stack into the AWS PyTorch GPU DLC without moving the
# DLC's torch.
#
# A script rather than a RUN heredoc: the image builds run a plain `docker build` with no
# BuildKit syntax directive, where RUN heredocs do not parse (see demucs-serving).
#
# requirements.lock holds every package with its SHA-256 and leaves out torch, triton and
# the CUDA wheels, and pip runs with --require-hashes --no-deps, so nothing outside the
# lock is resolved. The checks after the install are the ones that matter on a GPU
# endpoint: torch is still the DLC's CUDA build, and the classes serve.py loads exist.
set -euo pipefail

LOCK_FILE="${LOCK_FILE:-/tmp/requirements.lock}"
DIFFUSERS_VERSION="${DIFFUSERS_VERSION:?DIFFUSERS_VERSION must be set by the Dockerfile}"

grep -q "^diffusers==$DIFFUSERS_VERSION " "$LOCK_FILE" \
    || { echo "lock does not pin diffusers==$DIFFUSERS_VERSION" >&2; exit 1; }

before="$(python -c 'import torch; print(torch.__version__)')"
echo "=== DLC torch $before ==="

pip install --no-cache-dir --require-hashes --no-deps -r "$LOCK_FILE"

echo "=== checks ==="
python - "$before" "$DIFFUSERS_VERSION" <<'PY'
import sys

import diffusers
import torch
import transformers

before, want = sys.argv[1], sys.argv[2]
if torch.__version__ != before:
    raise SystemExit(f"torch moved from {before} to {torch.__version__}: inference would leave CUDA")
if "+cu" not in torch.__version__ and not torch.version.cuda:
    raise SystemExit(f"torch {torch.__version__} is not a CUDA build")
if diffusers.__version__ != want:
    raise SystemExit(f"diffusers is {diffusers.__version__}, not {want}")
for name in (
    "FluxPipeline", "FluxImg2ImgPipeline", "StableDiffusion3Pipeline",
    "StableDiffusion3Img2ImgPipeline", "StableDiffusionXLPipeline",
    "StableDiffusionXLImg2ImgPipeline", "FlowMatchEulerDiscreteScheduler",
    "EulerDiscreteScheduler", "FluxTransformer2DModel", "SD3Transformer2DModel",
    "UNet2DConditionModel", "AutoencoderKL", "Flux2Pipeline", "Flux2KleinPipeline", "Flux2Transformer2DModel",
    "AutoencoderKLFlux2", "QwenImagePipeline", "QwenImageImg2ImgPipeline",
    "QwenImageEditPipeline", "QwenImageTransformer2DModel", "AutoencoderKLQwenImage",
    "ZImagePipeline", "ZImageImg2ImgPipeline", "ZImageTransformer2DModel",
    "WanPipeline", "WanImageToVideoPipeline", "WanTransformer3DModel", "AutoencoderKLWan",
    "UniPCMultistepScheduler", "LTX2Pipeline", "LTX2ImageToVideoPipeline",
    "LTX2VideoTransformer3DModel", "AutoencoderKLLTX2Video", "AutoencoderKLLTX2Audio",
    "FluxControlNetPipeline", "FluxControlNetModel", "LTX2VideoDiffusionDecoderModel",
):
    getattr(diffusers, name)
# LTX-2's model_index.json names these from the pipeline's own module (library "ltx2"), not the
# top-level diffusers namespace.
import diffusers.pipelines.ltx2 as ltx2
for name in ("LTX2TextConnectors", "LTX2Vocoder", "LTX2VocoderWithBWE", "LTX2DurationHead"):
    getattr(ltx2, name)
for name in (
    "CLIPTextModel", "CLIPTextModelWithProjection", "T5EncoderModel", "CLIPTokenizer",
    "T5TokenizerFast", "Qwen3ForCausalLM", "Qwen3Model", "Qwen2Tokenizer", "Qwen2TokenizerFast",
    "Qwen2_5_VLForConditionalGeneration", "Qwen2VLProcessor",
    "Mistral3ForConditionalGeneration", "PixtralProcessor", "UMT5EncoderModel",
    "Gemma3ForConditionalGeneration", "GemmaTokenizerFast", "GemmaTokenizer",
    "Gemma4UnifiedForConditionalGeneration", "Gemma4ForConditionalGeneration",
    "Gemma4Processor", "Gemma4UnifiedProcessor",
):
    getattr(transformers, name)
# MiniMax-H3 Turbo is a LoRA adapter: diffusers loads it through peft, and its loader mixin must exist.
import peft  # noqa: F401
from diffusers.loaders import MiniMaxH3LoraLoaderMixin  # noqa: F401
# Wan's image-to-video pipeline calls ftfy.fix_text with no availability check (its text-to-video
# pipeline skips it when ftfy is missing), so a missing ftfy fails every i2v request.
import ftfy  # noqa: F401
from diffusers.utils import is_ftfy_available
if not is_ftfy_available():
    raise SystemExit("diffusers does not see ftfy")
# Video is written as H.264 with AAC audio by PyAV's bundled FFmpeg: the encoders must exist.
import av
from diffusers.utils import encode_video  # noqa: F401
missing = {"libx264", "aac"} - set(av.codecs_available)
if missing:
    raise SystemExit(f"PyAV's FFmpeg lacks the {sorted(missing)} encoder(s)")
print("torch", torch.__version__, "cuda", torch.version.cuda, "/ diffusers", diffusers.__version__,
      "/ transformers", transformers.__version__)
PY
