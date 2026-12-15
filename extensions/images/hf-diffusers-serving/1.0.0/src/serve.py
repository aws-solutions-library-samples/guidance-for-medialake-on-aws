"""Hugging Face diffusers serving container for the ``diffusers-async`` and
``diffusers-video-async`` profiles.

SageMaker's container contract: ``GET /ping`` and ``POST /invocations`` on port 8080, run
behind an asynchronous endpoint. An image model takes ``image.diffusers-request.v1``: the
images and ``result.json`` go to the request's ``output.resultPrefix`` in S3. A video model
(a Wan or LTX-2 pipeline) takes ``video.diffusers-request.v1`` and writes one H.264 MP4 and a
``video.diffusers-result.v1`` ``result.json`` there. Either way the response is a small
acknowledgement that SageMaker writes to its own output location. One endpoint serves one
model, so the model's pipeline class decides which request schema the endpoint accepts.

WHAT THIS CONTAINER TRUSTS

Only the staged bundle, and only after checking it. The weights are an imported Hub
repository, so nothing in them may choose code:

* At start the bundle is verified against ``MEDIALAKE_BUNDLE_DIGEST`` and the model
  directory must hold no Python files.
* ``model_index.json`` must name an allowlisted pipeline class, and every component must be
  an allowlisted ``(library, class)`` pair. The lists equal the vetting profiles'
  (``scripts/model_runtime/hub_vetting.DIFFUSERS_ASYNC`` for images,
  ``DIFFUSERS_VIDEO_ASYNC`` for video); a test pins them.
* The pipeline class is looked up on the ``diffusers`` module by that allowlisted name, never
  through ``DiffusionPipeline`` auto-loading or ``custom_pipeline``, and it loads with
  ``local_files_only=True`` and ``use_safetensors=True``. The Hub is offline for the whole
  process, so nothing can be fetched, and ``trust_remote_code`` is never passed.

The device is CUDA and is checked at start: a diffusion model on CPU would take hours per
image and still report success.
"""

from __future__ import annotations

import contextlib
import gc
import hashlib
import inspect
import io
import json
import logging
import os
import pathlib
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Set before diffusers, transformers or huggingface_hub can be imported.
for _name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
    os.environ[_name] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ.setdefault("HF_HOME", "/tmp/hf-home")

import boto3  # noqa: E402
from PIL import Image  # noqa: E402

PORT = 8080
IMAGE_ID = "hf-diffusers-serving"
IMAGE_VERSION = "1.0.0"
REQUEST_SCHEMA = "image.diffusers-request.v1"
RESULT_SCHEMA = "image.diffusers-result.v1"
VIDEO_REQUEST_SCHEMA = "video.diffusers-request.v1"
VIDEO_RESULT_SCHEMA = "video.diffusers-result.v1"
ACK_SCHEMA = "image.model-ack.v1"
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
DEVICE = os.environ.get("DIFFUSERS_DEVICE", "cuda")
DTYPE = os.environ.get("DIFFUSERS_DTYPE", "bfloat16")

#: Equal to hub_vetting.DIFFUSERS_ASYNC.diffusers_pipelines (pinned by a test).
ALLOWED_PIPELINES = frozenset(
    {
        "FluxPipeline",
        "FluxImg2ImgPipeline",
        "StableDiffusion3Pipeline",
        "StableDiffusionXLPipeline",
        "Flux2Pipeline",
        "Flux2KleinPipeline",
        "QwenImagePipeline",
        "QwenImageEditPipeline",
        "ZImagePipeline",
    }
)
#: Equal to hub_vetting.DIFFUSERS_ASYNC.diffusers_components (pinned by a test).
ALLOWED_COMPONENTS = frozenset(
    {
        ("diffusers", "FlowMatchEulerDiscreteScheduler"),
        ("diffusers", "EulerDiscreteScheduler"),
        ("diffusers", "FluxTransformer2DModel"),
        ("diffusers", "SD3Transformer2DModel"),
        ("diffusers", "UNet2DConditionModel"),
        ("diffusers", "AutoencoderKL"),
        ("transformers", "CLIPTextModel"),
        ("transformers", "CLIPTextModelWithProjection"),
        ("transformers", "T5EncoderModel"),
        ("transformers", "CLIPTokenizer"),
        ("transformers", "T5TokenizerFast"),
        ("diffusers", "Flux2Transformer2DModel"),
        ("diffusers", "AutoencoderKLFlux2"),
        ("diffusers", "QwenImageTransformer2DModel"),
        ("diffusers", "AutoencoderKLQwenImage"),
        ("diffusers", "ZImageTransformer2DModel"),
        ("transformers", "Qwen3ForCausalLM"),
        ("transformers", "Qwen3Model"),
        ("transformers", "Qwen2_5_VLForConditionalGeneration"),
        ("transformers", "Qwen2Tokenizer"),
        ("transformers", "Qwen2TokenizerFast"),
        ("transformers", "Qwen2VLProcessor"),
        ("transformers", "Mistral3ForConditionalGeneration"),
        ("transformers", "PixtralProcessor"),
    }
)
#: Boolean pipeline settings ``model_index.json`` may carry beside its components. Equal to
#: hub_vetting.DIFFUSERS_PIPELINE_SETTINGS (pinned by a test).
PIPELINE_SETTINGS = frozenset(
    {
        "force_zeros_for_empty_prompt",
        "requires_aesthetics_score",
        "is_distilled",
        "expand_timesteps",
    }
)
#: Numeric pipeline settings (a number in [0, 1]). Equal to hub_vetting.DIFFUSERS_NUMERIC_SETTINGS.
NUMERIC_SETTINGS = frozenset({"boundary_ratio"})

#: Video pipelines. Equal to hub_vetting.DIFFUSERS_VIDEO_ASYNC.diffusers_pipelines (pinned by a
#: test). Kept apart from ``ALLOWED_PIPELINES``: a model_index naming one of these is a video
#: model and takes only the video components below.
VIDEO_PIPELINES = frozenset(
    {"WanPipeline", "WanImageToVideoPipeline", "LTX2Pipeline", "MiniMaxH3ModularPipeline"}
)
#: Modular pipelines: the blocks class this code builds for each (never the repository's
#: ``_blocks_class_name``, which must equal it). Equal to hub_vetting.DIFFUSERS_MODULAR_BLOCKS.
MODULAR_BLOCKS = {"MiniMaxH3ModularPipeline": "MiniMaxH3Blocks"}
#: Where each MiniMax-H3 component is read from, and the class that reads it. The model_index's
#: loading specs (including ``pretrained_model_name_or_path``) are never used.
H3_COMPONENTS = {
    "text_encoder": ("transformers", "Qwen3VLForConditionalGeneration"),
    "tokenizer": ("transformers", "Qwen2TokenizerFast"),
    "processor": ("transformers", "Qwen3VLProcessor"),
    "vae": ("diffusers", "AutoencoderKLMiniMaxH3"),
    "audio_vae": ("diffusers", "AutoencoderKLMiniMaxH3Audio"),
    "transformer": ("diffusers", "MiniMaxH3Transformer3DModel"),
    "scheduler": ("diffusers", "MiniMaxH3Scheduler"),
    "audio_scheduler": ("diffusers", "MiniMaxH3Scheduler"),
}
#: Index entries that are accepted but never loaded: the reference-to-video partition is not
#: staged (the video profile's weight globs skip ``transformer_ref/``).
H3_UNUSED = frozenset({"transformer_ref"})
#: MiniMax-H3 workflows, both loading only ``transformer/``: ``fl2va`` serves a request with a
#: first frame, ``t2va`` a text-only one. ``fl2va`` cannot run without a keyframe (its
#: ``prepare_condition_latents`` step concatenates an empty list), so each request picks its own.
H3_WORKFLOW = "fl2va"
H3_TEXT_WORKFLOW = "t2va"
#: MiniMax-H3 Turbo: the catalog stages ``lightx2v/Minimax-h3-Turbo``'s 8-step FL2VA adapter as
#: ``lora/<H3_LORA_FILE>`` beside the base. Equal to ``hub_vetting.H3_LORA_FILE`` (a test pins it).
H3_LORA_DIR = "lora"
H3_LORA_FILE = "minimax_h3_fl2v_turbo_8step_v1.2_768p_bf16.safetensors"
#: The adapter was distilled at a video sigma shift of 6 (the base uses 12; audio stays 3), for
#: 8 model evaluations (the adapter card and the Turbo repository's 768p recipe).
H3_TURBO_VIDEO_SHIFT = 6.0
H3_VIDEO_OUTPUTS = ["videos", "audio", "sampling_rate"]
#: Equal to hub_vetting.DIFFUSERS_VIDEO_ASYNC.diffusers_components (pinned by a test).
VIDEO_COMPONENTS = frozenset(
    {
        ("diffusers", "UniPCMultistepScheduler"),
        ("diffusers", "FlowMatchEulerDiscreteScheduler"),
        ("diffusers", "WanTransformer3DModel"),
        ("diffusers", "AutoencoderKLWan"),
        ("transformers", "UMT5EncoderModel"),
        ("transformers", "T5TokenizerFast"),
        ("diffusers", "LTX2VideoTransformer3DModel"),
        ("diffusers", "AutoencoderKLLTX2Video"),
        ("diffusers", "AutoencoderKLLTX2Audio"),
        ("ltx2", "LTX2TextConnectors"),
        ("ltx2", "LTX2Vocoder"),
        ("transformers", "Gemma3ForConditionalGeneration"),
        ("transformers", "GemmaTokenizerFast"),
        ("transformers", "Qwen3VLForConditionalGeneration"),
        ("transformers", "Qwen2TokenizerFast"),
        ("transformers", "Qwen3VLProcessor"),
        ("diffusers", "AutoencoderKLMiniMaxH3"),
        ("diffusers", "AutoencoderKLMiniMaxH3Audio"),
        ("diffusers", "MiniMaxH3Transformer3DModel"),
        ("diffusers", "MiniMaxH3Scheduler"),
        # LTX-2.5 (Lightricks/LTX-2.5-Diffusers): a Gemma 4 text encoder, enhancer and
        # processor, a duration head and the BWE vocoder.
        ("transformers", "Gemma4UnifiedForConditionalGeneration"),
        ("transformers", "Gemma4ForConditionalGeneration"),
        ("transformers", "Gemma4Processor"),
        ("transformers", "Gemma4UnifiedProcessor"),
        ("ltx2", "LTX2DurationHead"),
        ("ltx2", "LTX2VocoderWithBWE"),
        # Named by LTX-2.5's index; its folder is never staged and LTX2Pipeline has no such
        # argument, so it is never loaded.
        ("diffusers", "LTX2VideoDiffusionDecoderModel"),
        ("transformers", "GemmaTokenizer"),
    }
)
#: The image-to-video class built from a text-to-video pipeline's components. Chosen by this
#: code, never by the repository. ``WanImageToVideoPipeline`` is image-to-video only.
I2V = {
    "WanPipeline": "WanImageToVideoPipeline",
    "WanImageToVideoPipeline": "WanImageToVideoPipeline",
    "LTX2Pipeline": "LTX2ImageToVideoPipeline",
    "MiniMaxH3ModularPipeline": "MiniMaxH3ModularPipeline",
}
TEXT_TO_VIDEO = frozenset({"WanPipeline", "LTX2Pipeline", "MiniMaxH3ModularPipeline"})
#: The image-to-image class built from a text-to-image pipeline's components. Chosen by
#: this code, never by the repository. ``None``: the pipeline has no text-to-image mode.
IMG2IMG = {
    "FluxPipeline": "FluxImg2ImgPipeline",
    "FluxImg2ImgPipeline": "FluxImg2ImgPipeline",
    "StableDiffusion3Pipeline": "StableDiffusion3Img2ImgPipeline",
    "StableDiffusionXLPipeline": "StableDiffusionXLImg2ImgPipeline",
    # FLUX.2 [klein] takes an optional source image itself (no strength): one class, both tasks.
    # FLUX.2 [dev] takes source images as references itself, like klein.
    "Flux2Pipeline": "Flux2Pipeline",
    "Flux2KleinPipeline": "Flux2KleinPipeline",
    "QwenImagePipeline": "QwenImageImg2ImgPipeline",
    # Qwen-Image-Edit only edits: it needs a source image and has no text-to-image mode.
    "QwenImageEditPipeline": "QwenImageEditPipeline",
    "ZImagePipeline": "ZImageImg2ImgPipeline",
}
TEXT_TO_IMAGE = frozenset(
    {
        "FluxPipeline",
        "StableDiffusion3Pipeline",
        "StableDiffusionXLPipeline",
        "Flux2Pipeline",
        "Flux2KleinPipeline",
        "QwenImagePipeline",
        "ZImagePipeline",
    }
)
#: ControlNet model classes the container loads from the staged ``controlnet/`` directory
#: (``hub_vetting.DIFFUSERS_ASYNC.diffusers_controlnets``; a test pins the two). The ControlNet
#: is never named by ``model_index.json``: the container itself builds
#: ``FluxControlNetPipeline`` from the base ``FluxPipeline``'s components plus this one model.
ALLOWED_CONTROLNETS = frozenset({"FluxControlNetModel"})
CONTROLNET_DIR = "controlnet"
#: The ControlNets are trained on FLUX.1-dev, not the 4-step schnell the plain ``FluxPipeline``
#: defaults suit: 28 steps, guidance 3.5, the full 512-token T5 prompt.
CONTROL_SCALE_DEFAULT = 0.6
#: Pipelines that size the output from the source image: it is sent as is (not resized to
#: width x height) and width/height are not passed.
EDIT_ONLY = frozenset({"QwenImageEditPipeline"})


#: Weights fit the GPU when weights plus max(20 %, 6 GB) of headroom do (the vetting rule).
HEADROOM_RATIO = 0.20
HEADROOM_MIN_BYTES = 6 * 10**9
#: Offloaded weights live in host memory; the load reads them once and pins a copy. Measured on
#: FLUX.1-schnell (34 GB of weights): 61 GB peak host memory, so 1.9 times the weights.
OFFLOAD_HOST_RATIO = 1.9


#: A video model needs more headroom than an image of the same weights: activations grow with
#: frames x pixels and the VAE decode peaks. Equal to hub_vetting.DIFFUSERS_VIDEO_ASYNC.
VIDEO_HEADROOM_RATIO = 0.30
VIDEO_HEADROOM_MIN_BYTES = 8 * 10**9


def plan_memory(
    weight_bytes: int,
    gpu_bytes: int,
    host_bytes: int,
    gpu_count: int = 1,
    headroom_ratio: float = HEADROOM_RATIO,
    headroom_min_bytes: int = HEADROOM_MIN_BYTES,
) -> str:
    """``gpu`` when the weights fit one GPU, ``multi-gpu`` when they fit the GPUs together,
    ``offload`` when they fit host memory instead.

    ``gpu_bytes`` is one GPU's memory. ``multi-gpu`` loads the pipeline with diffusers
    ``device_map="balanced"``, which splits it (layer by layer when a component is larger than
    a GPU) across all GPUs. Offload streams the transformer's blocks from host memory to the GPU one at a time (diffusers
    group offload on a CUDA stream), so a model larger than the GPU still serves, more slowly.
    Neither fits: ``ModelTooLarge``, before any weight is read.
    """
    headroom = max(int(weight_bytes * headroom_ratio), headroom_min_bytes)
    if weight_bytes + headroom <= gpu_bytes:
        return "gpu"
    if gpu_count > 1 and weight_bytes + headroom <= gpu_bytes * gpu_count:
        return "multi-gpu"
    if weight_bytes * OFFLOAD_HOST_RATIO <= host_bytes:
        return "offload"
    raise ModelTooLarge(
        f"{weight_bytes / 1e9:.1f} GB of weights fit neither the GPU ({gpu_bytes / 1e9:.1f} GB) "
        f"nor host memory ({host_bytes / 1e9:.1f} GB) with headroom"
    )


class ModelTooLarge(RuntimeError):
    """The model cannot be served on this instance."""


def weight_bytes_of(model_dir: pathlib.Path) -> int:
    return sum(f.stat().st_size for f in model_dir.rglob("*.safetensors"))


def host_memory_bytes() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def hardware_report() -> dict[str, Any]:
    """The machine this container runs on, for ``result.json``.

    A pooled endpoint may be served by any of its instance types, and the job result must
    name the one that ran; the worker matches this block to each type's known hardware.
    gpuName is None and the GPU numbers are 0 without CUDA. Never raises.
    """
    name: str | None = None
    count = 0
    per_gpu = 0
    try:
        import torch  # noqa: PLC0415

        if DEVICE == "cuda" and torch.cuda.is_available():
            count = torch.cuda.device_count()
            props = torch.cuda.get_device_properties(0)
            name, per_gpu = props.name, int(props.total_memory)
    except Exception:  # noqa: BLE001 - a report that cannot be had must not fail the job
        pass
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            host = next(
                int(line.split()[1]) * 1024 for line in handle if line.startswith("MemTotal:")
            )
    except (OSError, StopIteration, ValueError):
        host = host_memory_bytes()
    return {"gpuName": name, "gpuCount": count, "gpuMemoryBytes": per_gpu, "hostMemoryBytes": host}


class _Defaults:
    def __init__(
        self,
        steps: int,
        guidance: float,
        size: int,
        max_sequence_length: int | None,
        guidance_arg: str = "guidance_scale",
        negative_default: str | None = None,
    ):
        self.steps = steps
        self.guidance = guidance
        self.size = size
        self.max_sequence_length = max_sequence_length
        #: The pipeline argument ``options.guidanceScale`` feeds (Qwen-Image: true CFG).
        self.guidance_arg = guidance_arg
        #: Qwen-Image runs true CFG only when a negative prompt is given.
        self.negative_default = negative_default


#: Per pipeline family. FLUX.1-schnell is timestep-distilled: 4 steps, no guidance, and its
#: T5 prompt length is capped at 256 tokens.
DEFAULTS = {
    "FluxPipeline": _Defaults(4, 0.0, 1024, 256),
    "FluxImg2ImgPipeline": _Defaults(4, 0.0, 1024, 256),
    "StableDiffusion3Pipeline": _Defaults(28, 7.0, 1024, None),
    "StableDiffusionXLPipeline": _Defaults(30, 5.0, 1024, None),
    # FLUX.2 [klein] 4B is step-distilled: 4 steps; guidance is ignored by the distilled model.
    # FLUX.2 [dev] is guidance-distilled: 50 steps at guidance 4.0.
    "Flux2Pipeline": _Defaults(50, 4.0, 1024, None),
    "Flux2KleinPipeline": _Defaults(4, 1.0, 1024, None),
    "QwenImagePipeline": _Defaults(50, 4.0, 1328, None, "true_cfg_scale", " "),
    "QwenImageEditPipeline": _Defaults(50, 4.0, 1024, None, "true_cfg_scale", " "),
    # Z-Image-Turbo is distilled: 9 steps (8 transformer passes) and no guidance.
    "ZImagePipeline": _Defaults(9, 0.0, 1024, None),
}
#: FLUX.1 [dev] is guidance-distilled (``transformer/config.json`` ``guidance_embeds``): 28 steps
#: at guidance 3.5 and a 512-token T5 prompt, not schnell's 4 steps at no guidance. Also what a
#: ``FluxControlNetPipeline`` request uses (the ControlNets are trained on FLUX.1 [dev]); that
#: class is never a ``model_index.json`` class, so it is not in ``DEFAULTS``.
FLUX_DEV_DEFAULTS = _Defaults(28, 3.5, 1024, 512)
CONTROL_DEFAULTS = FLUX_DEV_DEFAULTS


class _VideoFamily:
    """What differs between video model families: the sizes and lengths they were trained on."""

    def __init__(
        self,
        name: str,
        size_multiple: int,
        frame_step: int,
        width: int,
        height: int,
        frames: int,
        fps: int,
        steps: int,
        guidance: float,
        guidance_2: float | None = None,
        i2v_guidance: float | None = None,
        i2v_guidance_2: float | None = None,
        negative: str | None = None,
        frame_offset: int = 1,
        round_up: bool = False,
        min_frames: int = 0,
        distilled: bool = False,
        fixed_schedule: bool = False,
    ):
        self.name = name
        #: Width and height are rounded down to a multiple of this (the VAE and patch stride).
        self.size_multiple = size_multiple
        #: The frame count is ``frame_step * k + 1`` (the VAE's temporal stride).
        self.frame_step = frame_step
        self.width, self.height, self.frames, self.fps = width, height, frames, fps
        self.steps, self.guidance, self.guidance_2 = steps, guidance, guidance_2
        self.i2v_guidance = guidance if i2v_guidance is None else i2v_guidance
        self.i2v_guidance_2 = guidance_2 if i2v_guidance_2 is None else i2v_guidance_2
        self.negative = negative
        #: The frame count is ``frame_step * k + frame_offset`` (H3: ``17 * k + 5``).
        self.frame_offset = frame_offset
        #: Round the frame count up (H3: down would fall below its 5 second minimum).
        self.round_up = round_up
        self.min_frames = min_frames
        #: Guidance-distilled: no guidance scale, no negative prompt, and the frame rate is
        #: fixed at ``fps`` (MiniMax-H3).
        self.distilled = distilled
        #: A distilled model runs an explicit sigma schedule: its step count is not a choice.
        self.fixed_schedule = fixed_schedule


#: The negative prompt Wan's own reference scripts use.
WAN_NEGATIVE = (
    "色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，"
    "低质量，JPEG压缩残留，丑陋的，残缺的，多余的手指，画得不好的手部，画得不好的脸部，畸形的，"
    "毁容的，形态畸形的肢体，手指融合，静止不动的画面，杂乱的背景，三条腿，背景人很多，倒着走"
)
LTX_NEGATIVE = (
    "shaky, glitchy, low quality, worst quality, deformed, distorted, disfigured, motion smear, "
    "motion artifacts, fused fingers, bad anatomy, weird hand, ugly, transition, static"
)
#: Defaults from each model card. Wan2.2 TI2V-5B: 1280x704, 121 frames at 24 fps, 50 steps,
#: guidance 5. Wan2.2 A14B: 832x480 (the 480p setting, a quarter of the 720p cost on a 14B
#: model split across L40S GPUs), 81 frames at 16 fps, 40 steps, guidance 4 / 3 (text) and
#: 3.5 / 3.5 (image) for the high- and low-noise experts. LTX-2: 768x512, 121 frames at 24 fps.
VIDEO_FAMILIES = {
    "wan-ti2v": _VideoFamily("wan-ti2v", 32, 4, 1280, 704, 121, 24, 50, 5.0, negative=WAN_NEGATIVE),
    "wan-a14b": _VideoFamily(
        "wan-a14b", 16, 4, 832, 480, 81, 16, 40, 4.0, 3.0, 3.5, 3.5, negative=WAN_NEGATIVE
    ),
    "ltx2": _VideoFamily("ltx2", 32, 8, 768, 512, 121, 24, 40, 4.0, negative=LTX_NEGATIVE),
    # MiniMax-H3 (card: 24 fps, 5 to 15 s, 768 p short edge, 50 steps, guidance distilled).
    # Platform caps are tighter than the card: the canvas is 1280x704 (a multiple of 32 inside
    # the 1280x720 pixel cap, not 1344x768) and a clip is 124 frames (5.2 s, the shortest the
    # model makes and the most the 129 frame cap holds).
    "minimax-h3": _VideoFamily(
        "minimax-h3",
        32,
        17,
        1280,
        704,
        124,
        24,
        50,
        0.0,
        frame_offset=5,
        round_up=True,
        min_frames=120,
        distilled=True,
    ),
    # MiniMax-H3 Turbo: the same model with the 8-step LoRA, run on its own schedule (8 model
    # evaluations; the step count is not a choice). Same platform caps as the base.
    "minimax-h3-turbo": _VideoFamily(
        "minimax-h3-turbo",
        32,
        17,
        1280,
        704,
        124,
        24,
        8,
        0.0,
        frame_offset=5,
        round_up=True,
        min_frames=120,
        distilled=True,
        fixed_schedule=True,
    ),
    # LTX-2.5 (``Lightricks/LTX-2.5-Diffusers``): the distilled transformer the model index names,
    # run unguided on its 8-sigma schedule (diffusers' ltx2 docs); no negative prompt applies.
    "ltx2-5": _VideoFamily("ltx2-5", 32, 8, 768, 512, 121, 24, 8, 1.0, fixed_schedule=True),
}
#: Arguments passed to ``LTX2Pipeline`` so LTX-2.0 samples as its card shows: the installed
#: diffusers' defaults are the newer 2.3 ones (spatio-temporal and modality guidance, the
#: cross-timestep switch). Dropped when the pipeline does not take them (``_accepted``).
LTX2_LEGACY_ARGS = {
    "stg_scale": 0.0,
    "modality_scale": 1.0,
    "guidance_rescale": 0.0,
    "audio_guidance_scale": None,
    "audio_stg_scale": None,
    "audio_modality_scale": None,
    "audio_guidance_rescale": None,
    "spatio_temporal_guidance_blocks": None,
    "use_cross_timestep": False,
}

#: Hard caps, so no request is meant to run for hours. The invocation timeout (one hour) is the
#: backstop. Equal to ``DIFFUSERS_VIDEO_LIMITS`` in ``diffusers-video-async.ts`` (a test pins it).
VIDEO_MIN_SIDE, VIDEO_MAX_SIDE = 256, 1280
VIDEO_MAX_PIXELS = 1280 * 720
VIDEO_MIN_FRAMES, VIDEO_MAX_FRAMES = 9, 129
VIDEO_MIN_FPS, VIDEO_MAX_FPS = 8, 30
VIDEO_MAX_SECONDS = 10
VIDEO_MAX_STEPS = 60
#: frames x pixels x steps: the largest default (Wan2.2 TI2V-5B, 121 x 1280x704 x 50 = 5.4e9)
#: fits, a larger request than any model card's own is refused.
VIDEO_MAX_WORK = 6_000_000_000
#: The largest MP4 the worker will copy (``MAX_GENERATED_VIDEO_BYTES`` in the contract adapter).
MAX_VIDEO_BYTES = 200 * 1024 * 1024

MAX_PROMPT_CHARS = 4000
MIN_SIDE, MAX_SIDE, SIDE_STEP = 256, 2048, 16
MAX_STEPS = 100
MAX_IMAGES = 4
MAX_INPUT_BYTES = 30 * 1024 * 1024
MAX_INPUT_PIXELS = 4096 * 4096
Image.MAX_IMAGE_PIXELS = MAX_INPUT_PIXELS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(IMAGE_ID)
s3 = boto3.client("s3")


class ContractError(ValueError):
    """The request is wrong; answered 422 and never retried."""


class ModelRefused(RuntimeError):
    """The staged model is outside the allowlist; the container refuses to start."""


# ─── Model checks and loading ──────────────────────────────────────────────


def check_model_dir(model_dir: pathlib.Path) -> tuple[str, dict[str, tuple[str, str]]]:
    """``(pipeline class, components)`` from ``model_index.json``, or refuse.

    Every non-underscore entry is a component ``[library, class]``. ``[null, null]`` is an
    absent optional component and is skipped.
    """
    code = sorted(str(p.relative_to(model_dir)) for p in model_dir.rglob("*.py"))
    if code:
        raise ModelRefused(f"the model directory holds Python files: {code[:5]}")
    index_path = model_dir / "model_index.json"
    try:
        index = json.loads(index_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelRefused(f"model_index.json is missing or not JSON: {exc}") from exc
    if not isinstance(index, dict):
        raise ModelRefused("model_index.json is not an object")
    pipeline = index.get("_class_name")
    if pipeline not in ALLOWED_PIPELINES and pipeline not in VIDEO_PIPELINES:
        raise ModelRefused(f"pipeline class {pipeline!r} is not allowlisted")
    allowed = VIDEO_COMPONENTS if pipeline in VIDEO_PIPELINES else ALLOWED_COMPONENTS
    modular = pipeline in MODULAR_BLOCKS
    if modular and index.get("_blocks_class_name") != MODULAR_BLOCKS[pipeline]:
        raise ModelRefused(
            f"modular blocks {index.get('_blocks_class_name')!r} are not allowlisted"
        )
    components: dict[str, tuple[str, str]] = {}
    for name, value in index.items():
        if name.startswith("_"):
            continue
        if modular:
            # [library, class, loading spec]: the spec is data and is never read; the class
            # must be the one this code loads under that name.
            if name in H3_UNUSED:
                continue
            if not (isinstance(value, list) and len(value) == 3) or name not in H3_COMPONENTS:
                raise ModelRefused(f"component {name!r} is not one this image loads")
            if tuple(value[:2]) != H3_COMPONENTS[name]:
                raise ModelRefused(f"component {name!r} = {value[:2]} is not allowlisted")
            components[name] = H3_COMPONENTS[name]
            continue
        if name in PIPELINE_SETTINGS:
            if not isinstance(value, bool):
                raise ModelRefused(f"pipeline setting {name!r} is not a boolean")
            continue
        if name in NUMERIC_SETTINGS:
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1
            ):
                raise ModelRefused(f"pipeline setting {name!r} is not a number in [0, 1]")
            continue
        if not (isinstance(value, list) and len(value) == 2):
            raise ModelRefused(f"component {name!r} is not a [library, class] pair")
        library, cls = value
        if library is None and cls is None:
            continue
        if (library, cls) not in allowed:
            raise ModelRefused(f"component {name!r} = {library}.{cls} is not allowlisted")
        components[name] = (library, cls)
    if modular and set(components) != set(H3_COMPONENTS):
        raise ModelRefused(
            f"the modular index lacks {sorted(set(H3_COMPONENTS) - set(components))}"
        )
    return str(pipeline), components


def video_family_of(pipeline_class: str, model_dir: pathlib.Path) -> _VideoFamily | None:
    """The video family of a pipeline class, or ``None`` for an image model.

    The two Wan 2.2 families share their classes and differ in ``model_index.json``: the A14B
    models name a ``boundary_ratio`` (two experts), TI2V-5B does not.
    """
    if pipeline_class not in VIDEO_PIPELINES:
        return None
    if pipeline_class == "LTX2Pipeline":
        # LTX-2.5 ships a ``duration_head/`` component that LTX-2.0 and 2.3 do not have.
        return VIDEO_FAMILIES["ltx2-5" if (model_dir / "duration_head").is_dir() else "ltx2"]
    if pipeline_class == "MiniMaxH3ModularPipeline":
        return VIDEO_FAMILIES["minimax-h3-turbo" if (model_dir / H3_LORA_DIR).is_dir() else "minimax-h3"]
    index = json.loads((model_dir / "model_index.json").read_text())
    return VIDEO_FAMILIES["wan-a14b" if index.get("boundary_ratio") is not None else "wan-ti2v"]


def _guidance_embeds(model_dir: pathlib.Path, pipeline_class: str) -> bool:
    """Whether a FLUX.1 transformer takes a guidance embedding (``[dev]``) rather than none."""
    if pipeline_class not in ("FluxPipeline", "FluxImg2ImgPipeline"):
        return False
    try:
        config = json.loads((model_dir / "transformer" / "config.json").read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(config, dict) and config.get("guidance_embeds") is True


def _defaults(engine: Engine, controlled: bool) -> _Defaults:
    """The request defaults: FLUX.1 [dev]'s for a ControlNet request or a guidance-distilled model."""
    if controlled or engine.guidance_distilled:
        return FLUX_DEV_DEFAULTS
    return DEFAULTS[engine.pipeline_class]


def check_controlnet_dir(model_dir: pathlib.Path, pipeline_class: str) -> int | None:
    """The staged ``controlnet/`` directory's ``num_mode`` (``None``: no modes), or refuse.

    Only a ``FluxControlNetModel`` beside a ``FluxPipeline`` base is served. Python files are
    already refused by :func:`check_model_dir` (it scans the whole tree).
    """
    directory = model_dir / CONTROLNET_DIR
    if pipeline_class != "FluxPipeline":
        raise ModelRefused(f"a ControlNet needs a FluxPipeline base, not {pipeline_class!r}")
    try:
        config = json.loads((directory / "config.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelRefused(f"controlnet/config.json is missing or not JSON: {exc}") from exc
    if not isinstance(config, dict) or config.get("_class_name") not in ALLOWED_CONTROLNETS:
        raise ModelRefused(f"controlnet class {config!r:.80} is not allowlisted")
    if not list(directory.glob("*.safetensors")) or any(
        p.suffix in {".bin", ".pt", ".pth", ".ckpt"} for p in directory.rglob("*")
    ):
        raise ModelRefused("controlnet/ must hold safetensors weights only")
    modes = config.get("num_mode")
    if modes is not None and (isinstance(modes, bool) or not isinstance(modes, int) or modes < 1):
        raise ModelRefused(f"controlnet num_mode {modes!r} is not a positive integer")
    return modes


def check_h3_lora_dir(model_dir: pathlib.Path) -> pathlib.Path | None:
    """The staged Turbo adapter, or ``None`` when there is no ``lora/`` directory, or refuse.

    The directory must hold exactly the one named safetensors file: nothing else is read.
    """
    folder = model_dir / H3_LORA_DIR
    if not os.path.isdir(folder):
        return None
    names = sorted(entry for _, _, files in os.walk(folder) for entry in files)
    if names != [H3_LORA_FILE]:
        raise ModelRefused(f"{H3_LORA_DIR}/ must hold only {H3_LORA_FILE}, not {names[:5]}")
    return folder / H3_LORA_FILE


def h3_lora_state(path: pathlib.Path) -> dict[str, Any]:
    """The adapter's tensors without its ``.alpha`` scalars, which diffusers 0.42.1 cannot take.

    ``MiniMaxH3LoraLoaderMixin.load_lora_weights`` refuses a file whose every key does not
    contain ``lora``, and the published adapter carries one ``<module>.alpha`` scalar per module.
    Dropping them is exact when each alpha equals its module's rank (diffusers then scales by
    ``alpha / rank = 1``, its default for alpha-less files); any other alpha is refused rather
    than loaded at the wrong strength.
    """
    from safetensors.torch import load_file  # noqa: PLC0415 - heavy, and only for Turbo

    raw = load_file(str(path), device="cpu")
    state: dict[str, Any] = {}
    for key, value in raw.items():
        if not key.endswith(".alpha"):
            state[key] = value
            continue
        down = raw.get(key[: -len(".alpha")] + ".lora_A.default.weight")
        if down is None or float(value) != float(down.shape[0]):
            raise ModelRefused(f"{key} is not the rank of its adapter module")
    if not any("lora_B" in k for k in state):
        raise ModelRefused(f"{path.name} holds no LoRA weights")
    return state


def load_h3_lora(diffusers: Any, transformer: Any, path: pathlib.Path) -> None:
    """Load the Turbo adapter into the (CPU, bfloat16) transformer with diffusers' own loader.

    Uses the loader mixin's converter and ``load_lora_into_transformer`` (peft underneath). No
    repository code runs: the file is tensors only.
    """
    mixin = diffusers.loaders.MiniMaxH3LoraLoaderMixin
    state, metadata = mixin.lora_state_dict(h3_lora_state(path), return_lora_metadata=True)
    state = {k: v for k, v in state.items() if k.startswith(f"{mixin.transformer_name}.")}
    if not state:
        raise ModelRefused(f"{path.name} has no weights for the transformer")
    mixin.load_lora_into_transformer(
        state, transformer=transformer, adapter_name="turbo", metadata=metadata
    )


class H3Runner:
    """MiniMax-H3 behind one call: the text conditioner (on its own GPU when there are two) and
    the denoise-and-decode pipeline, both ``ModularPipeline`` workflows built by :func:`load_h3`.
    """

    def __init__(
        self,
        rest: Any,
        conditioner: Any = None,
        text_rest: Any = None,
        text_conditioner: Any = None,
    ):
        #: The ``fl2va`` pair (a request with a first frame) and the ``t2va`` pair (text only).
        self.rest = rest
        self.conditioner = conditioner
        self.text_rest = text_rest if text_rest is not None else rest
        self.text_conditioner = text_conditioner if text_rest is not None else conditioner

    def __call__(self, kwargs: dict[str, Any]) -> tuple[Any, Any, int]:
        """``(frames F x H x W x 3 in [0, 1], audio 2 x samples, sample rate)``."""
        kwargs = dict(kwargs)
        prompt = kwargs.pop("prompt")
        if kwargs.get("image") is None and kwargs.get("last_image") is None:
            kwargs.pop("image", None)
            rest, conditioner = self.text_rest, self.text_conditioner
        else:
            rest, conditioner = self.rest, self.conditioner
        if conditioner is not None:
            out = rest(
                state=conditioner(prompt=prompt),
                output=H3_VIDEO_OUTPUTS,
                output_type="np",
                **kwargs,
            )
        else:
            out = rest(prompt=prompt, output=H3_VIDEO_OUTPUTS, output_type="np", **kwargs)
        return out["videos"][0], out["audio"][0].float().cpu(), int(out["sampling_rate"])


def load_h3(
    model_dir: pathlib.Path, dtype: Any, torch: Any, diffusers: Any, gpu_bytes: int, gpus: int
) -> tuple[H3Runner, str]:
    """Build MiniMax-H3 from the staged directory, with no remote code and no Hub access.

    Each component is read from its own subdirectory by the class :data:`H3_COMPONENTS` names and
    handed to the blocks with ``update_components``; ``load_components`` (which follows the
    index's ``pretrained_model_name_or_path``) is never called. The weights stay in host memory
    and a ``ComponentsManager`` moves each component onto its GPU while it runs, which is the
    loading diffusers documents for MiniMax-H3: with two or more GPUs the text encoder gets
    ``cuda:1`` and the rest ``cuda:0``; with one, a single manager serves both.
    """
    import transformers  # noqa: PLC0415 - heavy, and only after the checks

    weights = {
        d: sum(f.stat().st_size for f in (model_dir / d).glob("*.safetensors"))
        for d in ("transformer", "text_encoder")
    }
    need = max(weights.values()) + VIDEO_HEADROOM_MIN_BYTES
    if need > gpu_bytes:
        raise ModelTooLarge(
            f"the largest MiniMax-H3 component needs {need / 1e9:.1f} GB on one GPU "
            f"({gpu_bytes / 1e9:.1f} GB available)"
        )
    total = weight_bytes_of(model_dir)
    if total * 1.1 > host_memory_bytes():
        raise ModelTooLarge(f"{total / 1e9:.1f} GB of weights do not fit host memory")
    objects: dict[str, Any] = {}
    for name, (library, cls_name) in H3_COMPONENTS.items():
        klass = getattr(diffusers if library == "diffusers" else transformers, cls_name)
        kwargs: dict[str, Any] = {"local_files_only": True}
        if name in ("text_encoder", "vae", "audio_vae", "transformer"):
            kwargs.update(dtype=dtype, use_safetensors=True)
        objects[name] = klass.from_pretrained(str(model_dir / name), **kwargs)
    objects["vae"].enable_tiling()
    lora = check_h3_lora_dir(model_dir)
    if lora is not None:
        load_h3_lora(diffusers, objects["transformer"], lora)
        objects["scheduler"].set_shift(H3_TURBO_VIDEO_SHIFT)
    blocks = getattr(diffusers, MODULAR_BLOCKS["MiniMaxH3ModularPipeline"])()
    split = gpus >= 2
    text_manager = None
    if split:
        text_manager = diffusers.ComponentsManager()
        text_manager.enable_auto_cpu_offload(device=f"{DEVICE}:1")
        rest_names = ("transformer", "vae", "audio_vae", "scheduler", "audio_scheduler")
    else:
        rest_names = tuple(objects)
    manager = diffusers.ComponentsManager()
    if split:
        manager.enable_auto_cpu_offload(device=f"{DEVICE}:0")
    else:
        manager.enable_auto_cpu_offload(device=DEVICE, memory_reserve_margin="12GB")
    # One pair per workflow over the same component objects and the same managers (a manager
    # adds an object it already holds only once), so the weights are not duplicated.
    pairs = []
    for name in (H3_WORKFLOW, H3_TEXT_WORKFLOW):
        workflow = blocks.get_workflow(name)
        conditioner = None
        if split:
            conditioner = workflow.sub_blocks.pop("text_encoder").init_pipeline(
                None, components_manager=text_manager
            )
            conditioner.update_components(
                **{k: objects[k] for k in ("text_encoder", "tokenizer", "processor")}
            )
        rest = workflow.init_pipeline(None, components_manager=manager)
        rest.update_components(**{k: objects[k] for k in rest_names})
        pairs.append((rest, conditioner))
    (rest, conditioner), (text_rest, text_conditioner) = pairs
    return (
        H3Runner(rest, conditioner, text_rest, text_conditioner),
        "split-2" if split else "manager",
    )


class Engine:
    """The loaded pipeline, its image-to-image twin, and a lock (one GPU, one job)."""

    def __init__(
        self,
        pipeline_class: str,
        text_pipe: Any,
        img2img_pipe: Any,
        torch_mod: Any,
        memory_mode: str = "gpu",
        video_family: _VideoFamily | None = None,
        control_pipe: Any = None,
        control_modes: int | None = None,
        guidance_distilled: bool = False,
    ):
        self.pipeline_class = pipeline_class
        #: A ``FluxPipeline`` whose transformer takes a guidance embedding (FLUX.1 [dev]) uses
        #: ``FLUX_DEV_DEFAULTS``, not schnell's.
        self.guidance_distilled = guidance_distilled
        self.memory_mode = memory_mode
        #: Set for a video model: its defaults. A video engine takes video requests only.
        self.video_family = video_family
        self.text_pipe = text_pipe
        self.img2img_pipe = img2img_pipe
        #: ``FluxControlNetPipeline`` when a ``controlnet/`` directory is staged, else ``None``.
        self.control_pipe = control_pipe
        #: The ControlNet's ``num_mode`` (a Union ControlNet takes ``control_mode``), or ``None``.
        self.control_modes = control_modes
        self.torch = torch_mod
        self.lock = threading.Lock()

    @classmethod
    def load(cls, model_dir: pathlib.Path) -> Engine:
        pipeline_class, _ = check_model_dir(model_dir)
        import diffusers  # noqa: PLC0415 - heavy, and only after the checks
        import torch  # noqa: PLC0415

        if DEVICE == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available; refusing to serve a diffusion model on CPU")
        dtype = {"bfloat16": torch.bfloat16, "float16": torch.float16}.get(DTYPE)
        if dtype is None:
            raise RuntimeError(f"DIFFUSERS_DTYPE must be bfloat16 or float16, not {DTYPE!r}")
        gpu = torch.cuda.get_device_properties(0).total_memory if DEVICE == "cuda" else 0
        gpus = torch.cuda.device_count() if DEVICE == "cuda" else 1
        family = video_family_of(pipeline_class, model_dir)
        headroom = (
            (VIDEO_HEADROOM_RATIO, VIDEO_HEADROOM_MIN_BYTES)
            if family
            else (HEADROOM_RATIO, HEADROOM_MIN_BYTES)
        )
        if pipeline_class in MODULAR_BLOCKS:
            runner, mode = load_h3(model_dir, dtype, torch, diffusers, gpu, gpus)
            logger.info("loaded %s, memory %s", pipeline_class, mode)
            return cls(pipeline_class, runner, runner, torch, mode, family)
        mode = plan_memory(weight_bytes_of(model_dir), gpu, host_memory_bytes(), gpus, *headroom)
        loader = getattr(diffusers, pipeline_class)
        kwargs: dict[str, Any] = {"device_map": "balanced"} if mode == "multi-gpu" else {}
        pipe = loader.from_pretrained(
            str(model_dir),
            torch_dtype=dtype,
            local_files_only=True,
            use_safetensors=True,
            **kwargs,
        )
        if mode == "multi-gpu":
            pass  # placed by device_map
        elif mode == "gpu":
            pipe = pipe.to(DEVICE)
        else:
            # The VAE stays on the GPU: it is small, and some VAEs (Qwen-Image's) run their
            # encoder's layers without a forward the offload hooks see, so an offloaded VAE
            # meets a GPU input with CPU weights ("Input type CUDABFloat16 and weight type
            # CPUBFloat16"), measured on Qwen-Image-Edit on ml.g6e.8xlarge.
            exclude = ["vae"] if "vae" in getattr(pipe, "components", {}) else []
            pipe.enable_group_offload(
                onload_device=torch.device(DEVICE),
                offload_device=torch.device("cpu"),
                offload_type="block_level",
                num_blocks_per_group=1,
                use_stream=True,
                exclude_modules=exclude,
            )
        logger.info("loaded %s, memory %s", pipeline_class, mode)
        if family:
            return cls._video(pipeline_class, pipe, loader, diffusers, dtype, torch, mode, family)
        twin = getattr(diffusers, IMG2IMG[pipeline_class])
        # from_pipe casts the shared components to float32 unless told the dtype. That doubles
        # their memory in place: Qwen-Image (58 GB in bfloat16) ran an 80 GB GPU out of memory.
        img2img = pipe if twin is loader else twin.from_pipe(pipe, dtype=dtype)
        text = pipe if pipeline_class in TEXT_TO_IMAGE else None
        control_pipe, control_modes = None, None
        if (model_dir / CONTROLNET_DIR).is_dir():
            control_modes = check_controlnet_dir(model_dir, pipeline_class)
            controlnet = diffusers.FluxControlNetModel.from_pretrained(
                str(model_dir / CONTROLNET_DIR),
                torch_dtype=dtype,
                local_files_only=True,
                use_safetensors=True,
            )
            if mode == "gpu":
                controlnet = controlnet.to(DEVICE)
            elif mode == "multi-gpu":
                controlnet = controlnet.to(f"{DEVICE}:0")
            else:
                controlnet.enable_group_offload(
                    onload_device=torch.device(DEVICE),
                    offload_device=torch.device("cpu"),
                    offload_type="block_level",
                    num_blocks_per_group=1,
                    use_stream=True,
                )
            # Shares the base components; dtype as above, or from_pipe casts to float32.
            control_pipe = diffusers.FluxControlNetPipeline.from_pipe(
                pipe, controlnet=controlnet, dtype=dtype
            )
            logger.info("controlnet loaded, num_mode %s", control_modes)
        return cls(
            pipeline_class,
            text,
            img2img,
            torch,
            mode,
            control_pipe=control_pipe,
            control_modes=control_modes,
            guidance_distilled=_guidance_embeds(model_dir, pipeline_class),
        )

    @classmethod
    def _video(
        cls,
        pipeline_class: str,
        pipe: Any,
        loader: Any,
        diffusers: Any,
        dtype: Any,
        torch: Any,
        mode: str,
        family: _VideoFamily,
    ) -> Engine:
        # The VAE decode of a long clip is the memory peak; decode in tiles.
        if hasattr(pipe.vae, "enable_tiling"):
            pipe.vae.enable_tiling()
        if family.name.startswith("wan") and mode != "offload":
            # Wan's own examples run the VAE in float32; its bfloat16 decode shows banding.
            pipe.vae.to(torch.float32)
        twin = getattr(diffusers, I2V[pipeline_class])
        # from_pipe shares the components (see the image twin above for why dtype is passed).
        i2v = pipe if twin is loader else twin.from_pipe(pipe, dtype=dtype)
        text = pipe if pipeline_class in TEXT_TO_VIDEO else None
        return cls(pipeline_class, text, i2v, torch, mode, family)


# ─── Request handling ──────────────────────────────────────────────────────


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://") or "/" not in uri[5:]:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    bucket, key = uri[5:].split("/", 1)
    if not bucket or not key:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    return bucket, key


def _int(options: dict, name: str, default: int, low: int, high: int) -> int:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ContractError(f"options.{name} must be an integer in [{low}, {high}]")
    return value


def _float(options: dict, name: str, default: float, low: float, high: float) -> float:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ContractError(f"options.{name} must be a number in [{low}, {high}]")
    return float(value)


def _side(options: dict, name: str, default: int) -> int:
    value = _int(options, name, default, MIN_SIDE, MAX_SIDE)
    if value % SIDE_STEP:
        raise ContractError(f"options.{name} must be a multiple of {SIDE_STEP}")
    return value


def parse_request(body: bytes, engine: Engine) -> dict[str, Any]:
    """Validate the whole request before any S3 call or GPU work."""
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict) or request.get("schema") != REQUEST_SCHEMA:
        raise ContractError(f"request.schema must be {REQUEST_SCHEMA!r}")
    inp = request.get("input")
    options = request.get("options") or {}
    output = request.get("output")
    if not isinstance(inp, dict) or not isinstance(options, dict) or not isinstance(output, dict):
        raise ContractError("request.input, request.options and request.output must be objects")
    prompt = inp.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ContractError(f"input.prompt must be 1 to {MAX_PROMPT_CHARS} characters")
    negative = inp.get("negativePrompt")
    if negative is not None and (not isinstance(negative, str) or len(negative) > MAX_PROMPT_CHARS):
        raise ContractError(f"input.negativePrompt must be at most {MAX_PROMPT_CHARS} characters")
    image_uri = inp.get("imageUri")
    if image_uri is not None:
        _parse_s3_uri(image_uri)
    control_uri = inp.get("controlImageUri")
    control_mode = options.get("controlMode")
    if control_uri is None:
        if control_mode is not None or "controlnetConditioningScale" in options:
            raise ContractError("options.controlMode needs input.controlImageUri")
    else:
        _parse_s3_uri(control_uri)
        if engine.control_pipe is None:
            raise ContractError("this model has no ControlNet: input.controlImageUri is refused")
        if image_uri is not None:
            raise ContractError("input.controlImageUri cannot be combined with input.imageUri")
        if engine.control_modes is None:
            if control_mode is not None:
                raise ContractError("this ControlNet takes no options.controlMode")
        else:
            control_mode = _int(options, "controlMode", -1, 0, engine.control_modes - 1)
    if image_uri is None and control_uri is None and engine.text_pipe is None:
        raise ContractError(f"{engine.pipeline_class} needs input.imageUri (image-to-image only)")
    d = _defaults(engine, bool(control_uri))
    seed = options.get("seed")
    if seed is not None and (
        isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32
    ):
        raise ContractError("options.seed must be an integer in [0, 2^32)")
    prefix = output.get("resultPrefix")
    bucket, key_prefix = _parse_s3_uri(prefix if isinstance(prefix, str) else "")
    return {
        "job_id": str(request.get("jobId") or ""),
        "prompt": prompt,
        "negative": negative,
        "image_uri": image_uri,
        "control_uri": control_uri,
        "control_mode": control_mode,
        "control_scale": _float(
            options, "controlnetConditioningScale", CONTROL_SCALE_DEFAULT, 0.0, 2.0
        ),
        "strength": _float(inp, "strength", 0.6, 0.05, 1.0),
        "width": _side(options, "width", d.size),
        "height": _side(options, "height", d.size),
        "steps": _int(options, "steps", d.steps, 1, MAX_STEPS),
        "guidance": _float(options, "guidanceScale", d.guidance, 0.0, 30.0),
        "count": _int(options, "numImages", 1, 1, MAX_IMAGES),
        "seed": seed if seed is not None else int.from_bytes(os.urandom(4), "big"),
        "out_bucket": bucket,
        "out_prefix": key_prefix.rstrip("/"),
    }


def _load_input_image(uri: str, width: int | None, height: int | None) -> Image.Image:
    """The source image as RGB, resized to ``width`` x ``height`` unless they are ``None``."""
    bucket, key = _parse_s3_uri(uri)
    head = s3.head_object(Bucket=bucket, Key=key)
    if int(head.get("ContentLength") or 0) > MAX_INPUT_BYTES:
        raise ContractError(f"input image exceeds {MAX_INPUT_BYTES} bytes")
    raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ContractError(f"input image exceeds {MAX_INPUT_BYTES} bytes")
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ContractError(f"input image is not a readable image: {exc}") from exc
    image = image.convert("RGB")
    if width is None or height is None:
        return image
    return image.resize((width, height), Image.Resampling.LANCZOS)


def _pipeline_kwargs(req: dict[str, Any], engine: Engine) -> dict[str, Any]:
    d = _defaults(engine, bool(req["control_uri"]))
    kwargs: dict[str, Any] = {
        "prompt": req["prompt"],
        "num_inference_steps": req["steps"],
        d.guidance_arg: req["guidance"],
        "num_images_per_prompt": req["count"],
        "generator": engine.torch.Generator(device=DEVICE).manual_seed(req["seed"]),
    }
    if engine.pipeline_class not in EDIT_ONLY:
        kwargs["width"] = req["width"]
        kwargs["height"] = req["height"]
    negative = req["negative"] or d.negative_default
    if negative and not engine.pipeline_class.startswith("Flux"):
        kwargs["negative_prompt"] = negative
    limit = d.max_sequence_length
    if limit is not None:
        kwargs["max_sequence_length"] = limit
    return kwargs


def _accepted(pipe: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """The arguments this pipeline's ``__call__`` takes.

    The families differ: SDXL's image-to-image pipeline has no ``width``/``height`` (the source
    image, already resized, sets the size), and an unknown keyword is a ``TypeError``.
    """
    params = inspect.signature(pipe.__call__ if not inspect.isfunction(pipe) else pipe).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


# ─── Video requests ────────────────────────────────────────────────────────


def _optional_int(options: dict, name: str, low: int, high: int) -> int | None:
    if options.get(name) is None:
        return None
    return _int(options, name, low, low, high)


def parse_video_request(body: bytes, engine: Engine) -> dict[str, Any]:
    """Validate a ``video.diffusers-request.v1`` before any S3 call or GPU work.

    Values the caller left out stay ``None`` and take the family's defaults in
    :func:`resolve_video`, once the source image (which sets the aspect) is known.
    """
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict) or request.get("schema") != VIDEO_REQUEST_SCHEMA:
        raise ContractError(f"request.schema must be {VIDEO_REQUEST_SCHEMA!r}")
    inp = request.get("input")
    options = request.get("options") or {}
    output = request.get("output")
    if not isinstance(inp, dict) or not isinstance(options, dict) or not isinstance(output, dict):
        raise ContractError("request.input, request.options and request.output must be objects")
    prompt = inp.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ContractError(f"input.prompt must be 1 to {MAX_PROMPT_CHARS} characters")
    negative = inp.get("negativePrompt")
    if negative is not None and (not isinstance(negative, str) or len(negative) > MAX_PROMPT_CHARS):
        raise ContractError(f"input.negativePrompt must be at most {MAX_PROMPT_CHARS} characters")
    image_uri = inp.get("imageUri")
    if image_uri is not None:
        _parse_s3_uri(image_uri)
    elif engine.text_pipe is None:
        raise ContractError(f"{engine.pipeline_class} needs input.imageUri (image-to-video only)")
    seed = options.get("seed")
    if seed is not None and (
        isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32
    ):
        raise ContractError("options.seed must be an integer in [0, 2^32)")
    guidance = options.get("guidanceScale")
    if guidance is not None:
        guidance = _float(options, "guidanceScale", 0.0, 0.0, 30.0)
    if engine.video_family is not None and engine.video_family.distilled:
        if guidance is not None or negative:
            raise ContractError(
                f"{engine.video_family.name} is guidance-distilled: it takes no guidanceScale "
                "and no negativePrompt"
            )
    width = _optional_int(options, "width", VIDEO_MIN_SIDE, VIDEO_MAX_SIDE)
    height = _optional_int(options, "height", VIDEO_MIN_SIDE, VIDEO_MAX_SIDE)
    for name, value in (("width", width), ("height", height)):
        if value is not None and value % SIDE_STEP:
            raise ContractError(f"options.{name} must be a multiple of {SIDE_STEP}")
    if (width is None) != (height is None):
        raise ContractError("options.width and options.height go together")
    prefix = output.get("resultPrefix")
    bucket, key_prefix = _parse_s3_uri(prefix if isinstance(prefix, str) else "")
    return {
        "job_id": str(request.get("jobId") or ""),
        "prompt": prompt,
        "negative": negative,
        "image_uri": image_uri,
        "width": width,
        "height": height,
        "num_frames": _optional_int(options, "numFrames", VIDEO_MIN_FRAMES, VIDEO_MAX_FRAMES),
        "fps": _optional_int(options, "fps", VIDEO_MIN_FPS, VIDEO_MAX_FPS),
        "seconds": _optional_int(options, "durationSeconds", 1, VIDEO_MAX_SECONDS),
        "steps": _optional_int(options, "steps", 1, VIDEO_MAX_STEPS),
        "guidance": guidance,
        "seed": seed if seed is not None else int.from_bytes(os.urandom(4), "big"),
        "out_bucket": bucket,
        "out_prefix": key_prefix.rstrip("/"),
    }


def _snap_frames(frames: int, step: int, offset: int = 1, up: bool = False) -> int:
    """The largest ``step * k + offset`` not above ``frames`` (the smallest not below it when
    ``up``), and at least ``step + offset``."""
    if up:
        return max(step + offset, -(-(frames - offset) // step) * step + offset)
    return max(step + offset, (frames - offset) // step * step + offset)


def _round_size(width: int, height: int, family: _VideoFamily) -> tuple[int, int]:
    """Round down to the family's multiple, inside the side and pixel caps."""
    m = family.size_multiple
    low = -(-VIDEO_MIN_SIDE // m) * m
    width = min(max(width // m * m, low), VIDEO_MAX_SIDE // m * m)
    height = min(max(height // m * m, low), VIDEO_MAX_SIDE // m * m)
    while width * height > VIDEO_MAX_PIXELS:
        if width >= height:
            width -= m
        else:
            height -= m
    return width, height


def _fit_size(src_w: int, src_h: int, family: _VideoFamily) -> tuple[int, int]:
    """A width and height with the source's aspect ratio and about the family's default area."""
    ratio = src_w / src_h
    height = (family.width * family.height / ratio) ** 0.5
    return _round_size(int(height * ratio), int(height), family)


def resolve_video(
    req: dict[str, Any], family: _VideoFamily, source: Image.Image | None
) -> dict[str, Any]:
    """The values the pipeline runs with: the request's, else the family's, inside the caps."""
    if req["width"] is not None:
        width, height = _round_size(req["width"], req["height"], family)
    elif source is not None:
        width, height = _fit_size(source.width, source.height, family)
    else:
        width, height = _round_size(family.width, family.height, family)
    if family.distilled and req["fps"] not in (None, family.fps):
        raise ContractError(f"{family.name} generates at {family.fps} fps only")
    fps = req["fps"] or family.fps
    if req["num_frames"] is not None:
        wanted = req["num_frames"]
    elif req["seconds"] is not None:
        wanted = req["seconds"] * fps
    else:
        wanted = family.frames
    if wanted > VIDEO_MAX_FRAMES:
        raise ContractError(
            f"{wanted} frames exceed the limit of {VIDEO_MAX_FRAMES}; ask for fewer frames "
            "or a shorter duration"
        )
    if wanted < family.min_frames:
        raise ContractError(
            f"{wanted} frames are fewer than the {family.min_frames} ({family.min_frames / fps:g} s) "
            f"{family.name} generates; ask for a longer clip"
        )
    frames = _snap_frames(wanted, family.frame_step, family.frame_offset, family.round_up)
    if frames > VIDEO_MAX_FRAMES:
        raise ContractError(
            f"{wanted} frames round up to {frames}, over the limit of {VIDEO_MAX_FRAMES}"
        )
    if family.fixed_schedule and req["steps"] is not None:
        raise ContractError(f"{family.name} has a fixed distilled schedule: options.steps is refused")
    steps = req["steps"] or family.steps
    work = frames * width * height * steps
    if work > VIDEO_MAX_WORK:
        raise ContractError(
            f"{frames} frames of {width}x{height} at {steps} steps is {work:.2e} units of work "
            f"(limit {VIDEO_MAX_WORK:.1e}); lower the size, the frame count or the steps"
        )
    image = source is not None
    guidance = req["guidance"]
    if guidance is None:
        guidance = family.i2v_guidance if image else family.guidance
    return {
        "width": width,
        "height": height,
        "frames": frames,
        "fps": fps,
        "steps": steps,
        "guidance": guidance,
        "guidance_2": family.i2v_guidance_2 if image else family.guidance_2,
        "negative": req["negative"] or family.negative,
    }


def _video_kwargs(
    req: dict[str, Any], run: dict[str, Any], family: _VideoFamily, engine: Engine
) -> dict[str, Any]:
    if family.name.startswith("minimax-h3"):
        return {
            "prompt": req["prompt"],
            "height": run["height"],
            "width": run["width"],
            "num_frames": run["frames"],
            # H3 counts sigma grid points, the terminal 0 included: N model evaluations need N + 1.
            "num_inference_steps": run["steps"] + 1,
            "generator": engine.torch.Generator().manual_seed(req["seed"]),
        }
    kwargs: dict[str, Any] = {
        "prompt": req["prompt"],
        "negative_prompt": run["negative"],
        "height": run["height"],
        "width": run["width"],
        "num_frames": run["frames"],
        "num_inference_steps": run["steps"],
        "guidance_scale": run["guidance"],
        "generator": engine.torch.Generator(device=DEVICE).manual_seed(req["seed"]),
        "output_type": "np",
        "return_dict": False,
    }
    if family.name == "wan-a14b":
        kwargs["guidance_scale_2"] = run["guidance_2"]
    if family.name == "ltx2":
        kwargs["frame_rate"] = float(run["fps"])
        kwargs.update(LTX2_LEGACY_ARGS)
    if family.name == "ltx2-5":
        from diffusers.pipelines.ltx2.utils import DISTILLED_SIGMA_VALUES  # noqa: PLC0415

        kwargs["frame_rate"] = float(run["fps"])
        kwargs["sigmas"] = list(DISTILLED_SIGMA_VALUES)
        kwargs["audio_guidance_scale"] = 1.0
    return kwargs


def encode_mp4(
    frames: Any, fps: int, path: str, audio: Any = None, audio_rate: int | None = None
) -> None:
    """Write float RGB ``frames`` (F x H x W x 3, in [0, 1]) as H.264 yuv420p, with AAC audio."""
    from diffusers.utils import encode_video  # noqa: PLC0415 - needs PyAV, installed in the image

    encode_video(frames, fps=fps, output_path=path, audio=audio, audio_sample_rate=audio_rate)


@contextlib.contextmanager
def _gpu_job(engine: Engine) -> Any:
    """One job at a time on the GPU, and its memory handed back when it ends.

    A failed job's tensors stay referenced by the exception until it is collected, so the next
    job met a nearly full GPU: two MiniMax-H3 Turbo jobs back to back both ran out of memory.
    """
    with engine.lock:
        try:
            yield
        finally:
            gc.collect()
            cuda = getattr(engine.torch, "cuda", None)
            if cuda is not None and getattr(cuda, "is_available", lambda: False)():
                cuda.empty_cache()


def handle_video_invocation(body: bytes, engine: Engine) -> dict[str, Any]:
    family = engine.video_family
    assert family is not None
    req = parse_video_request(body, engine)
    source = _load_input_image(req["image_uri"], None, None) if req["image_uri"] else None
    run = resolve_video(req, family, source)
    task = "image-to-video" if source is not None else "text-to-video"
    pipe = engine.img2img_pipe if source is not None else engine.text_pipe
    kwargs = _video_kwargs(req, run, family, engine)
    if source is not None:
        kwargs["image"] = source.resize((run["width"], run["height"]), Image.Resampling.LANCZOS)
    logger.info(
        "job %s: %s, %d frames of %dx%d, %d steps",
        req["job_id"],
        task,
        run["frames"],
        run["width"],
        run["height"],
        run["steps"],
    )
    with _gpu_job(engine):
        started = time.monotonic()
        if isinstance(pipe, H3Runner):
            video, audio, rate = pipe(kwargs)
        else:
            out = pipe(**_accepted(pipe, kwargs))
            video = out[0][0]
            audio = out[1][0].float().cpu() if len(out) > 1 and out[1] is not None else None
            rate = int(pipe.vocoder.config.output_sampling_rate) if audio is not None else None
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "video.mp4")
            encode_mp4(video, run["fps"], path, audio, rate)
            compute_seconds = round(time.monotonic() - started, 3)
            data = pathlib.Path(path).read_bytes()
    if len(data) > MAX_VIDEO_BYTES:
        raise RuntimeError(f"the encoded video is {len(data)} bytes (limit {MAX_VIDEO_BYTES})")
    frames = len(video)
    key = f"{req['out_prefix']}/video.mp4"
    s3.put_object(Bucket=req["out_bucket"], Key=key, Body=data, ContentType="video/mp4")
    result = {
        "schema": VIDEO_RESULT_SCHEMA,
        "task": task,
        "pipeline": engine.pipeline_class,
        "family": family.name,
        "video": {
            "uri": f"s3://{req['out_bucket']}/{key}",
            "contentType": "video/mp4",
            "width": int(video.shape[2]),
            "height": int(video.shape[1]),
            "frames": frames,
            "fps": run["fps"],
            "durationSeconds": round(frames / run["fps"], 3),
            "hasAudio": audio is not None,
            "sizeBytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "seed": req["seed"],
        "steps": run["steps"],
        "guidanceScale": run["guidance"],
        "computeSeconds": compute_seconds,
        "hardware": hardware_report(),
        "provenance": {
            "image": f"{IMAGE_ID}@{IMAGE_VERSION}",
            "bundleDigest": os.environ.get("MEDIALAKE_BUNDLE_DIGEST", ""),
        },
    }
    result_key = f"{req['out_prefix']}/result.json"
    s3.put_object(
        Bucket=req["out_bucket"],
        Key=result_key,
        Body=json.dumps(result).encode("utf-8"),
        ContentType="application/json",
    )
    return {
        "schema": ACK_SCHEMA,
        "resultUri": f"s3://{req['out_bucket']}/{result_key}",
        "summary": {"videos": 1, "frames": frames, "computeSeconds": compute_seconds},
    }


# ─── Image requests ────────────────────────────────────────────────────────


def handle_invocation(body: bytes, engine: Engine) -> dict[str, Any]:
    if engine.video_family is not None:
        return handle_video_invocation(body, engine)
    req = parse_request(body, engine)
    task = "image-to-image" if req["image_uri"] else "text-to-image"
    kwargs = _pipeline_kwargs(req, engine)
    if req["control_uri"]:
        # result.json's task stays text-to-image: the worker's contract adapter knows two values.
        kwargs["control_image"] = _load_input_image(req["control_uri"], req["width"], req["height"])
        kwargs["controlnet_conditioning_scale"] = req["control_scale"]
        if req["control_mode"] is not None:
            kwargs["control_mode"] = req["control_mode"]
        pipe = engine.control_pipe
    elif req["image_uri"]:
        edit = engine.pipeline_class in EDIT_ONLY
        kwargs["image"] = _load_input_image(
            req["image_uri"], None if edit else req["width"], None if edit else req["height"]
        )
        kwargs["strength"] = req["strength"]
        pipe = engine.img2img_pipe
    else:
        pipe = engine.text_pipe
    logger.info(
        "job %s: %s, %d image(s), %d steps", req["job_id"], task, req["count"], req["steps"]
    )
    with _gpu_job(engine):
        started = time.monotonic()
        images = pipe(**_accepted(pipe, kwargs)).images
        compute_seconds = round(time.monotonic() - started, 3)
    if len(images) != req["count"]:
        raise RuntimeError(f"the pipeline returned {len(images)} images, not {req['count']}")
    stored = []
    for index, image in enumerate(images):
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        data = buf.getvalue()
        key = f"{req['out_prefix']}/images/{index}.png"
        s3.put_object(Bucket=req["out_bucket"], Key=key, Body=data, ContentType="image/png")
        stored.append(
            {
                "uri": f"s3://{req['out_bucket']}/{key}",
                "contentType": "image/png",
                "width": image.width,
                "height": image.height,
                "sizeBytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    result = {
        "schema": RESULT_SCHEMA,
        "task": task,
        "pipeline": "FluxControlNetPipeline" if req["control_uri"] else engine.pipeline_class,
        "images": stored,
        "seed": req["seed"],
        "steps": req["steps"],
        "guidanceScale": req["guidance"],
        "computeSeconds": compute_seconds,
        "hardware": hardware_report(),
        "provenance": {
            "image": f"{IMAGE_ID}@{IMAGE_VERSION}",
            "bundleDigest": os.environ.get("MEDIALAKE_BUNDLE_DIGEST", ""),
        },
    }
    if req["image_uri"]:
        result["strength"] = req["strength"]
    if req["control_uri"]:
        result["control"] = {
            "mode": req["control_mode"],
            "conditioningScale": req["control_scale"],
        }
    result_key = f"{req['out_prefix']}/result.json"
    s3.put_object(
        Bucket=req["out_bucket"],
        Key=result_key,
        Body=json.dumps(result).encode("utf-8"),
        ContentType="application/json",
    )
    return {
        "schema": ACK_SCHEMA,
        "resultUri": f"s3://{req['out_bucket']}/{result_key}",
        "summary": {"images": len(stored), "computeSeconds": compute_seconds},
    }


# ─── HTTP ──────────────────────────────────────────────────────────────────


def make_handler(engine: Engine) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            logger.info(fmt, *args)

        def _respond(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/ping":
                self._respond(200, {"status": "ok", "pipeline": engine.pipeline_class})
            else:
                self._respond(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/invocations":
                self._respond(404, {"error": "not found"})
                return
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                self._respond(200, handle_invocation(body, engine))
            except ContractError as exc:
                logger.warning("contract error: %s", exc)
                self._respond(422, {"error": str(exc), "code": "CONTRACT_ERROR"})
            except Exception as exc:  # noqa: BLE001 - must not kill the server
                logger.exception("generation failed")
                self._respond(500, {"error": str(exc), "code": "GENERATION_FAILED"})

    return _Handler


def main() -> None:
    # verified before anything loads, so a wrong bundle fails the endpoint at
    # deploy time instead of failing every job.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files", len(verified))
    engine = Engine.load(MODEL_DIR)
    logger.info(
        "%s loaded on %s (%s); listening on :%d", engine.pipeline_class, DEVICE, DTYPE, PORT
    )
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(engine)).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
