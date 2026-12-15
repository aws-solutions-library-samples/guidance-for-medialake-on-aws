"""``vet_hub_model``: the pure Hub vetting rules.

One function decides whether a Hub repository at one commit may be staged for one serving
profile. It never calls the Hub: the caller passes the
``GET /api/models/<repo>/revision/<sha>?blobs=true&securityStatus=true`` response and the
contents of the small JSON files it read. Three callers use it:
* the staging project's ``VET_ONLY`` mode, against the live response;
* merge-request CI, against the committed snapshots in ``extensions/models/hub-snapshots/``,
  so CI never calls the Hub;
* the scheduled drift job, against a fresh live response.

Standard library only, because the staging container runs it with no wheels installed.

The rules, each with its refusal code:

* ``REPO_ID_INVALID``: the conservative ASCII form, no ``..``/``--``, a full 40-character
  commit SHA, and the Hub's canonical ``id`` equal to the request.
* ``FILE_NOT_ALLOWED`` / ``FILE_MISSING`` / ``PICKLE_ONLY``: only the profile's selection,
  weights in safetensors, ONNX or GGUF, plus named JSON, text and tokenizer files.
  ``WEIGHT_HEADER_INVALID`` and ``ONNX_EXTERNAL_DATA_INVALID`` are checked on downloaded bytes
  (:func:`check_weight_header`, :func:`check_onnx_external_data`).
* ``SECURITY_SCAN``: scans done and no file with issues.
* ``LICENSE_UNMAPPED`` / ``LICENSE_NOT_ALLOWED`` / ``LICENSE_OVERRIDE_REQUIRED``.
* ``GATED_NO_TOKEN``: a gated repository needs the deployment's Hub import token.
* ``REMOTE_CODE``: an ``auto_map``, a ``.py`` file or a diffusers class off the image's
  allowlist.
* ``DOES_NOT_FIT``: weights plus headroom against the profile's memory.
* ``HASH_MISMATCH``::func:`verify_file` while streaming (LFS SHA-256, else Git blob
  SHA-1).
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import posixpath
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: Bumped whenever a rule changes; a preflight result is bound to it (R8.5a).
RULES_VERSION = "2"

REPO_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")

#: Hub license identifiers with an approved SPDX equivalent. Anything else is refused.
HF_TO_SPDX: Mapping[str, str] = {
    "apache-2.0": "Apache-2.0",
    "mit": "MIT",
    "bsd-3-clause": "BSD-3-Clause",
    "cc-by-4.0": "CC-BY-4.0",
}
#: Must equal ``models.runtime.manifest.ALLOWED_LICENSES`` (a test pins the two together).
ALLOWED_LICENSES: frozenset[str] = frozenset(
    {
        "Apache-2.0",
        "MIT",
        "BSD-3-Clause",
        "CC-BY-4.0",
        "LicenseRef-SAM",
        "LicenseRef-FLUX-Non-Commercial",
        "LicenseRef-FLUX-1-dev-Non-Commercial",
        "LicenseRef-LTX-2-Community",
        "LicenseRef-MiniMax-H3-Community",
    }
)
#: Licences approved for named repositories only, reached only through a reviewed catalog
#: override (never an admin import). Must equal ``models.runtime.manifest.SCOPED_LICENSES``.
SCOPED_LICENSES: Mapping[str, frozenset[str]] = {
    "LicenseRef-SAM": frozenset({"facebook/sam3", "unsloth/sam3.1"}),
    "LicenseRef-FLUX-Non-Commercial": frozenset(
        {"black-forest-labs/FLUX.2-dev", "black-forest-labs/FLUX.2-klein-9B"}
    ),
    "LicenseRef-FLUX-1-dev-Non-Commercial": frozenset(
        {
            "black-forest-labs/FLUX.1-dev",
            "InstantX/FLUX.1-dev-Controlnet-Union",
            "Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0",
        }
    ),
    "LicenseRef-LTX-2-Community": frozenset(
        {"Lightricks/LTX-2", "Lightricks/LTX-2.5", "Lightricks/LTX-2.5-Diffusers"}
    ),
    "LicenseRef-MiniMax-H3-Community": frozenset(
        {"MiniMaxAI/MiniMax-H3", "lightx2v/Minimax-h3-Turbo"}
    ),
}
#: Hub values that are not a license and need a reviewed catalog override.
OVERRIDE_ONLY = frozenset({"other"})

WEIGHT_SUFFIXES = (".safetensors", ".onnx", ".onnx_data", ".gguf")
PICKLE_SUFFIXES = (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".h5", ".msgpack")
JSON_CONFIGS_WITH_CODE = ("config.json", "tokenizer_config.json", "model_index.json")


class Refusal(Exception):
    """One rule refused the import. ``code`` is stable; ``rule`` names the requirement.

    ``help`` is what an administrator does about it, with links, when there is something to do
    (a gated repository's terms). The UI shows it under the refusal.
    """

    def __init__(
        self, code: str, rule: str, message: str, help: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code, self.rule, self.message, self.help = code, rule, message, help

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "rule": self.rule,
            "message": self.message,
        }
        if self.help:
            out["help"] = self.help
        return out


HUB_SITE = "https://huggingface.co"
TOKENS_URL = f"{HUB_SITE}/settings/tokens"
GATED_REPOS_URL = f"{HUB_SITE}/settings/gated-repos"


def gated_access_help(repo: str) -> dict[str, Any]:
    """How to grant the import account access to a gated repository.

    Two things must both be true, and either missing gives the same 401/403: the account
    that owns the deployment's Hub import token has accepted the model's terms, and the token
    is allowed to read gated repositories.
    """
    from urllib.parse import quote

    owner, _, name = repo.partition("/")
    model_url = f"{HUB_SITE}/{quote(owner, safe='')}/{quote(name, safe='')}"
    return {
        "modelUrl": model_url,
        "tokensUrl": TOKENS_URL,
        "gatedReposUrl": GATED_REPOS_URL,
        "steps": [
            f"Sign in to Hugging Face as the account that owns the deployment's Hub import "
            f"token, open {model_url}, fill in the access form if one is shown and click "
            "'Agree and access repository'. Some repositories grant access at once; others "
            "wait for the author to approve it.",
            f"Check the request at {GATED_REPOS_URL}: it must say 'accepted'.",
            f"At {TOKENS_URL}, edit the token: under Repositories, tick 'Read access to "
            "contents of all public gated repos you can access'. A fine-grained token "
            "without it is refused even after the terms are accepted. Give it no write, "
            "admin or inference permission.",
            "Run the preflight again.",
        ],
    }


def gated_access_denied(repo: str, status: int) -> Refusal:
    """The Hub refused a file of a gated repository even though a token was sent."""
    return Refusal(
        "GATED_ACCESS_DENIED",
        "R9.5",
        f"the Hub answered {status} for {repo}: the import account has not been granted "
        "access, or the token cannot read gated repositories",
        gated_access_help(repo),
    )


@dataclass(frozen=True)
class Profile:
    """What one serving profile may stage.

    ``weights`` and ``files`` are glob patterns over repository paths; a selected file must match
    one. ``required`` are paths that must exist. ``memory_bytes`` is the GPU VRAM (or Lambda
    memory) the profile serves on; ``headroom_ratio`` and ``headroom_min_bytes`` are the runtime
    headroom added to the weights.
    """

    profile_id: str
    weights: tuple[str, ...]
    files: tuple[str, ...]
    required: tuple[str, ...] = ()
    #: Glob patterns never selected, even when ``weights`` or ``files`` match (a repository's
    #: alternate copy of a component, such as LTX-2.5's ``transformer_full/``).
    exclude: tuple[str, ...] = ()
    memory_bytes: int = 0
    headroom_ratio: float = 0.0
    headroom_min_bytes: int = 0
    allow_onnx_external_data: bool = False
    #: Instance classes the profile may use, smallest first, with their GPU memory. Vetting
    #: picks the first one the weights and headroom fit (``fit.instanceType``); an empty tuple
    #: means ``memory_bytes`` alone (no instance choice, e.g. Lambda).
    instances: tuple[tuple[str, int], ...] = ()
    #: Multi-GPU instances tried after ``instances`` when no single GPU fits, in preference
    #: order: ``(name, per-GPU bytes, GPU count, host bytes)``. The serving image splits the
    #: pipeline across the GPUs (``multi-gpu``) or, when even that does not fit, streams it from
    #: host memory (``offload``, only when ``host_bytes`` holds ``OFFLOAD_HOST_RATIO`` times the
    #: weights). Must match ``hub_package.INSTANCES`` (a test pins the two).
    multi_gpu_instances: tuple[tuple[str, int, int, int], ...] = ()
    #: diffusers ``model_index.json``: allowed ``_class_name`` values and component pairs.
    diffusers_pipelines: frozenset[str] = frozenset()
    diffusers_components: frozenset[tuple[str, str]] = frozenset()
    #: ``_class_name`` values a staged ``controlnet/config.json`` may carry (the serving image
    #: builds the ControlNet pipeline itself; ``model_index.json`` never names it).
    diffusers_controlnets: frozenset[str] = frozenset()
    #: ``config.json`` ``architectures`` the engine serves (empty: not checked). A
    #: transformers profile also reads the embedding width from ``hidden_size``.
    architectures: frozenset[str] = frozenset()
    #: An embedding profile: ``config.json`` must give the width as ``hidden_size``.
    embedding: bool = False
    #: A vision profile: the Hub ``pipeline_tag`` names the task, ``config.json`` the labels.
    vision_tasks: frozenset[str] = frozenset()
    #: A text-generation profile: ``pipeline_tag`` must be ``text-generation``,
    #: ``tokenizer_config.json`` must carry a chat template, and ``config.json`` names the
    #: context length (``max_position_embeddings``).
    text_generation: bool = False
    #: A segmentation profile: ``pipeline_tag`` must be ``mask-generation`` and ``config.json``
    #: a SAM 3 config (``model_type`` in ``segmentation_model_types``).
    segmentation_model_types: frozenset[str] = frozenset()
    #: An upscaling profile: the model family its fixed two-file selection serves (``seedvr2``).
    #: The repository has no ``config.json``; ``weights`` names the exact files and ``required``
    #: demands both, so nothing else can be staged.
    upscale_family: str = ""
    #: Alternative weight files of which exactly one is staged: the one the catalog entry names
    #: (``only_files`` of :func:`select_files`). They are also listed in ``weights``, so they
    #: are checked like any weight, and every other file of the profile is staged as usual.
    one_of: tuple[str, ...] = ()

    def headroom(self, weights: int) -> int:
        return max(int(weights * self.headroom_ratio), self.headroom_min_bytes)

    def plan(self, weights: int, min_gpu: int = 0) -> tuple[str, str, int, int] | None:
        """``(plan, instance, limit_bytes, gpu_count)`` for the weights, or None if none fits.

        ``gpu``: one GPU of the smallest single-GPU instance that fits. Otherwise the first
        multi-GPU instance that fits, as ``multi-gpu`` (weights plus headroom within the summed
        GPU memory) or ``offload`` (weights within host memory at ``OFFLOAD_HOST_RATIO``).
        """
        need = weights + self.headroom(weights)
        for name, vram in self.instances:
            if need <= vram and vram >= min_gpu:
                return "gpu", name, vram, 1
        for name, per_gpu, count, host in self.multi_gpu_instances:
            if per_gpu < min_gpu:
                continue  # a component that cannot be split does not fit this GPU
            if need <= per_gpu * count:
                return "multi-gpu", name, per_gpu * count, count
            if weights * OFFLOAD_HOST_RATIO <= host:
                return "offload", name, per_gpu * count, count
        return None


GIB = 1024**3

#: Host memory a model served by offload needs, times its weights (measured on FLUX.1-schnell).
#: Must equal ``hf-diffusers-serving``'s ``OFFLOAD_HOST_RATIO`` (a test pins the two).
OFFLOAD_HOST_RATIO = 1.9

#: ``diffusers-async`` on ``ml.g6e.xlarge`` (48 GB L40S), the first profile. The class
#: allowlist must equal the ``hf-diffusers-serving`` image's own (task 5.4 pins the two).
DIFFUSERS_ASYNC = Profile(
    profile_id="diffusers-async",
    weights=("*/diffusion_pytorch_model*.safetensors", "*/model*.safetensors"),
    files=(
        "model_index.json",
        "*/config.json",
        "scheduler/scheduler_config.json",
        "*/*.safetensors.index.json",
        "*/generation_config.json",
        "tokenizer*/tokenizer.json",
        "tokenizer*/tokenizer_config.json",
        "tokenizer*/special_tokens_map.json",
        "tokenizer*/added_tokens.json",
        "tokenizer*/chat_template.jinja",
        "tokenizer*/vocab.json",
        "tokenizer*/merges.txt",
        "tokenizer*/spiece.model",
        # A Pixtral processor (FLUX.2 [dev]): its image and processor settings.
        "tokenizer*/preprocessor_config.json",
        "tokenizer*/processor_config.json",
        # A Qwen2-VL processor (Qwen-Image-Edit): its tokenizer files and image settings.
        "processor/preprocessor_config.json",
        "processor/video_preprocessor_config.json",
        "processor/tokenizer.json",
        "processor/tokenizer_config.json",
        "processor/special_tokens_map.json",
        "processor/added_tokens.json",
        "processor/chat_template.jinja",
        "processor/vocab.json",
        "processor/merges.txt",
    ),
    required=("model_index.json",),
    memory_bytes=48 * 10**9,
    instances=(("ml.g6.2xlarge", 24 * 10**9), ("ml.g6e.xlarge", 48 * 10**9)),
    # Regions without g6e (eu-west-1): p4d.24xlarge is the primary (8 x A100 40 GB, 1152 GB host
    # memory), g5.12xlarge the cheaper fallback (4 x A10G 24 GB, 192 GB host memory). Only a
    # model that fits no single GPU reaches them. g6.12xlarge, g5.48xlarge and g6.48xlarge are
    # further admin choices for when the region has no capacity for the first two.
    multi_gpu_instances=(
        ("ml.p4d.24xlarge", 40 * 10**9, 8, 1152 * 10**9),
        ("ml.g5.12xlarge", 24 * 10**9, 4, 192 * 10**9),
        # 4 x L40S (48 GB each), 384 GB host memory: where the region offers g6e (us-east-1).
        ("ml.g6e.12xlarge", 48 * 10**9, 4, 384 * 10**9),
        ("ml.g6.12xlarge", 24 * 10**9, 4, 192 * 10**9),
        ("ml.g5.48xlarge", 24 * 10**9, 8, 768 * 10**9),
        ("ml.g6.48xlarge", 24 * 10**9, 8, 768 * 10**9),
        ("ml.g6e.24xlarge", 48 * 10**9, 4, 768 * 10**9),
        ("ml.g6e.48xlarge", 48 * 10**9, 8, 1536 * 10**9),
        ("ml.g5.24xlarge", 24 * 10**9, 4, 384 * 10**9),
        ("ml.g6.24xlarge", 24 * 10**9, 4, 384 * 10**9),
        # 8 x A100 80 GB / 8 x H100 80 GB: the choices for a model past 320 GB of GPU memory
        # or where the g6e quota is used up (FLUX.2 [dev]: 135 GB with headroom). Last: dearest.
        ("ml.p4de.24xlarge", 80 * 10**9, 8, 1152 * 10**9),
        ("ml.p5.48xlarge", 80 * 10**9, 8, 2048 * 10**9),
    ),
    headroom_ratio=0.20,
    headroom_min_bytes=6 * 10**9,
    diffusers_pipelines=frozenset(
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
    ),
    diffusers_controlnets=frozenset({"FluxControlNetModel"}),
    diffusers_components=frozenset(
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
    ),
)

#: ``diffusers-video-async``: text-to-video and image-to-video on the same ``hf-diffusers-serving``
#: image, in its own profile so the image allowlist (pipelines, components, files, instances,
#: headroom) never widens for the image models and the other way round. Video needs more
#: headroom than an image of the same weights (activations scale with frames x pixels, and
#: the VAE decode peaks), so 30 % or 8 GB. The weight globs are narrower than the image
#: profile's: a repository may carry a second copy of the text encoder (LTX-2 ships
#: ``text_encoder/diffusion_pytorch_model-*`` beside ``text_encoder/model-*``) and the unused
#: copy must not be staged. The tokenizers are the fast ones (``tokenizer.json``); the
#: SentencePiece ``spiece.model`` / ``tokenizer.model`` are not staged, so a reviewed unscanned
#: import stays within ``SCAN_REVIEW_SUFFIXES``. The pipeline and component lists must equal the image's video
#: part (``hf-diffusers-serving`` ``VIDEO_PIPELINES`` and ``VIDEO_COMPONENTS``; a test pins it).
DIFFUSERS_VIDEO_ASYNC = Profile(
    profile_id="diffusers-video-async",
    weights=(
        # ``transformer`` and Wan A14B's ``transformer_2`` only: MiniMax-H3's second partition
        # (``transformer_ref``, 66 GB, reference-to-video) is never staged.
        "transformer/diffusion_pytorch_model*.safetensors",
        "transformer_2/diffusion_pytorch_model*.safetensors",
        "vae/diffusion_pytorch_model*.safetensors",
        "audio_vae/diffusion_pytorch_model*.safetensors",
        "connectors/diffusion_pytorch_model*.safetensors",
        "vocoder/diffusion_pytorch_model*.safetensors",
        "text_encoder/model*.safetensors",
        # LTX-2.5: the Gemma 4 prompt enhancer and the duration head.
        "prompt_enhancer/model*.safetensors",
        "duration_head/diffusion_pytorch_model*.safetensors",
    ),
    files=(
        "model_index.json",
        # Named directories, not ``*/``: MiniMax-H3 keeps its original checkpoints (with remote
        # code) in ``FL2VA/`` and ``Ref2VA/`` beside the diffusers layout, and those are never staged.
        "transformer/config.json",
        "transformer_2/config.json",
        "vae/config.json",
        "audio_vae/config.json",
        "connectors/config.json",
        "vocoder/config.json",
        "text_encoder/config.json",
        "latent_upsampler/config.json",
        "scheduler/scheduler_config.json",
        "audio_scheduler/scheduler_config.json",
        "transformer/*.safetensors.index.json",
        "transformer_2/*.safetensors.index.json",
        "connectors/*.safetensors.index.json",
        "vae/*.safetensors.index.json",
        "text_encoder/model.safetensors.index.json",
        "text_encoder/generation_config.json",
        "tokenizer/tokenizer.json",
        "tokenizer/tokenizer_config.json",
        "tokenizer/special_tokens_map.json",
        "tokenizer/added_tokens.json",
        "tokenizer/chat_template.jinja",
        # MiniMax-H3's Qwen3-VL processor (image and video preprocessors, chat template).
        "processor/preprocessor_config.json",
        "processor/video_preprocessor_config.json",
        "processor/chat_template.json",
        "processor/tokenizer.json",
        "processor/tokenizer_config.json",
        # LTX-2.5: the prompt enhancer and a Gemma 4 processor.
        "prompt_enhancer/model.safetensors.index.json",
        "prompt_enhancer/generation_config.json",
        "prompt_enhancer/config.json",
        "duration_head/config.json",
        "processor/processor_config.json",
        "processor/special_tokens_map.json",
        "processor/added_tokens.json",
        "processor/chat_template.jinja",
    ),
    # LTX-2.5 also ships the full (SFT) transformer beside the distilled one the model index
    # names; it is loaded only by explicit code, so it is never staged.
    exclude=("transformer_full/*",),
    required=("model_index.json", "tokenizer/tokenizer.json"),
    memory_bytes=48 * 10**9,
    instances=(("ml.g6e.xlarge", 48 * 10**9), ("ml.g6e.2xlarge", 48 * 10**9)),
    # A 14B Wan or LTX-2 model fits no single 48 GB GPU. ml.g6e.12xlarge (4 x L40S, 192 GB) is
    # first: it is the multi-GPU type the test deployment has quota for, and the cheapest that
    # holds the 126 GB Wan A14B repositories. Everything else is an admin choice.
    multi_gpu_instances=(
        ("ml.g6e.12xlarge", 48 * 10**9, 4, 384 * 10**9),
        ("ml.p4d.24xlarge", 40 * 10**9, 8, 1152 * 10**9),
        ("ml.g6e.24xlarge", 48 * 10**9, 4, 768 * 10**9),
        ("ml.g6e.48xlarge", 48 * 10**9, 8, 1536 * 10**9),
        ("ml.g5.12xlarge", 24 * 10**9, 4, 192 * 10**9),
        ("ml.g6.12xlarge", 24 * 10**9, 4, 192 * 10**9),
        ("ml.g5.24xlarge", 24 * 10**9, 4, 384 * 10**9),
        ("ml.g6.24xlarge", 24 * 10**9, 4, 384 * 10**9),
        ("ml.g5.48xlarge", 24 * 10**9, 8, 768 * 10**9),
        ("ml.g6.48xlarge", 24 * 10**9, 8, 768 * 10**9),
        # 8 x 80 GB: the only types that hold a 62 GB component (MiniMax-H3's transformer and
        # text encoder) on one GPU; ``plan`` skips every smaller GPU for such a model.
        ("ml.p4de.24xlarge", 80 * 10**9, 8, 1152 * 10**9),
        ("ml.p5.48xlarge", 80 * 10**9, 8, 2048 * 10**9),
    ),
    headroom_ratio=0.30,
    headroom_min_bytes=8 * 10**9,
    diffusers_pipelines=frozenset(
        {
            "WanPipeline",
            "WanImageToVideoPipeline",
            "LTX2Pipeline",
            "MiniMaxH3ModularPipeline",
        }
    ),
    diffusers_components=frozenset(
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
            # MiniMax-H3 (a diffusers modular pipeline).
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
            # Named by LTX-2.5's index; its folder is never staged and LTX2Pipeline has no
            # such argument, so it is never loaded.
            ("diffusers", "LTX2VideoDiffusionDecoderModel"),
            ("transformers", "GemmaTokenizer"),
        }
    ),
)

#: ``tei-async``: text embeddings with Text Embeddings Inference on a
#: SageMaker async CPU endpoint. ``memory_bytes`` is host memory; the instances are CPU.
#: TEI is a Rust engine and runs no repository code; the architecture list is the subset of
#: TEI's that Media Lake has reviewed (encoder models served with their pooling config).
TEI_ASYNC = Profile(
    profile_id="tei-async",
    weights=("model.safetensors", "model-*-of-*.safetensors"),
    files=(
        "config.json",
        "model.safetensors.index.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.txt",
        "sentencepiece.bpe.model",
        "modules.json",
        "sentence_bert_config.json",
        "config_sentence_transformers.json",
        "1_Pooling/config.json",
    ),
    required=("config.json", "tokenizer.json"),
    embedding=True,
    memory_bytes=32 * 10**9,
    instances=(("ml.m5.xlarge", 16 * 10**9), ("ml.m5.2xlarge", 32 * 10**9)),
    headroom_ratio=1.0,
    headroom_min_bytes=4 * 10**9,
    architectures=frozenset(
        {
            "BertModel",
            "XLMRobertaModel",
            "RobertaModel",
            "CamembertModel",
            "MPNetModel",
            "ModernBertModel",
        }
    ),
)

#: ``onnx-asr-lambda``: Whisper speech recognition on Lambda with the
#: existing ``onnx-asr`` image. It imports an Optimum ONNX export the Hub already hosts (the
#: ``onnx-community/whisper-*`` repositories): the int8 encoder and merged decoder plus the four
#: JSON files the image loads, so staging copies files and runs no export. ``memory_bytes`` is
#: Lambda's 10 GB ceiling.
ONNX_ASR_LAMBDA = Profile(
    profile_id="onnx-asr-lambda",
    weights=("onnx/encoder_model_int8.onnx", "onnx/decoder_model_merged_int8.onnx"),
    files=(
        "config.json",
        "generation_config.json",
        "preprocessor_config.json",
        "tokenizer.json",
    ),
    required=(
        "onnx/encoder_model_int8.onnx",
        "onnx/decoder_model_merged_int8.onnx",
        "config.json",
        "generation_config.json",
        "preprocessor_config.json",
        "tokenizer.json",
    ),
    memory_bytes=10 * GIB,
    headroom_ratio=2.0,
    headroom_min_bytes=2 * GIB,
    architectures=frozenset({"WhisperForConditionalGeneration"}),
)

#: ``onnx-vision-lambda``: image classification and object detection on
#: Lambda with ``onnx-vision``, from an ONNX export the Hub hosts (``onnx/model.onnx``, no
#: external data). The architecture list is the heads ``onnx-vision`` post-processes.
ONNX_VISION_LAMBDA = Profile(
    profile_id="onnx-vision-lambda",
    weights=("onnx/model.onnx",),
    files=("config.json", "preprocessor_config.json"),
    required=("onnx/model.onnx", "config.json", "preprocessor_config.json"),
    memory_bytes=10 * GIB,
    headroom_ratio=2.0,
    headroom_min_bytes=1 * GIB,
    architectures=frozenset(
        {
            "ViTForImageClassification",
            "SwinForImageClassification",
            "ConvNextForImageClassification",
            "ResNetForImageClassification",
            "MobileNetV2ForImageClassification",
            "EfficientNetForImageClassification",
            "RTDetrForObjectDetection",
            "RtDetrV2ForObjectDetection",
            "DetrForObjectDetection",
            "YolosForObjectDetection",
        }
    ),
    vision_tasks=frozenset({"image-classification", "object-detection"}),
)

#: ``vllm-async``: chat text generation with vLLM on a SageMaker async GPU
#: endpoint. The fit is the design's rule, GPU memory at least 1.2 x the weights; the rest of the
#: GPU holds the KV cache. vLLM is started without remote code, so only architectures vLLM
#: implements natively are listed, and each was reviewed (decoder-only, safetensors weights).
VLLM_ASYNC = Profile(
    profile_id="vllm-async",
    weights=("model.safetensors", "model-*-of-*.safetensors"),
    files=(
        "config.json",
        "generation_config.json",
        "model.safetensors.index.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.json",
        "merges.txt",
        "tokenizer.model",
    ),
    required=("config.json", "tokenizer_config.json"),
    memory_bytes=48 * 10**9,
    instances=(("ml.g5.2xlarge", 24 * 10**9), ("ml.g6e.xlarge", 48 * 10**9)),
    headroom_ratio=0.20,
    headroom_min_bytes=2 * 10**9,
    architectures=frozenset(
        {
            "Qwen2ForCausalLM",
            "Qwen3ForCausalLM",
            "LlamaForCausalLM",
            "MistralForCausalLM",
        }
    ),
    text_generation=True,
)

#: ``sam-async``: Meta's Segment Anything on a SageMaker async GPU endpoint (``sam-serving``),
#: through transformers' ``Sam2Model`` or ``Sam3Model``. The weights are one float32
#: safetensors file (SAM 2.1 large 0.9 GB, SAM 3 3.4 GB); the repositories' ``.pt`` pickles
#: are never selected. Headroom is generous: activations at ~1000 px are a few GB.
SAM_ASYNC = Profile(
    profile_id="sam-async",
    weights=("model.safetensors",),
    files=(
        "config.json",
        "processor_config.json",
        "preprocessor_config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.json",
        "merges.txt",
    ),
    required=("model.safetensors", "config.json", "processor_config.json"),
    memory_bytes=24 * 10**9,
    instances=(("ml.g5.xlarge", 24 * 10**9), ("ml.g6.xlarge", 24 * 10**9)),
    headroom_ratio=1.0,
    headroom_min_bytes=4 * 10**9,
    architectures=frozenset(
        {"Sam2Model", "Sam2VideoModel", "Sam3Model", "Sam3VideoModel"}
    ),
    segmentation_model_types=frozenset({"sam2", "sam2_video", "sam3", "sam3_video"}),
)

SEEDVR_DITS = (
    "diffusion_models/seedvr2_3b_fp16.safetensors",
    "diffusion_models/seedvr2_7b_fp16.safetensors",
    "diffusion_models/seedvr2_7b_sharp_fp16.safetensors",
)

#: ``seedvr-async``: ByteDance's SeedVR2 (3B, 7B, 7B sharp) video and image super-resolution on a
#: SageMaker async GPU endpoint (``seedvr-serving``). The Comfy-Org repack is safetensors files in
#: fixed folders (a DiT, which also holds the two text embeddings as tensors, and the video VAE)
#: and has no ``config.json``; the vendored model code in the image defines the architecture and
#: loads both files strictly, so the selection is exactly one DiT (the catalog entry's) and the VAE
#: and no other path. Headroom is for video activations and the VAE at up to 1080p input (about
#: 20 GB, unmeasured), which makes a 48 GB GPU the smallest instance: the 3B's 7.3 GB of weights
#: plus 20 GB does not fit a 24 GB one, and the 7B's 17 GB leaves about 11 GB of that 48 GB spare.
SEEDVR_ASYNC = Profile(
    profile_id="seedvr-async",
    weights=(*SEEDVR_DITS, "vae/ema_vae_fp16.safetensors"),
    files=(),
    required=("vae/ema_vae_fp16.safetensors",),
    one_of=SEEDVR_DITS,
    memory_bytes=48 * 10**9,
    instances=(
        ("ml.g6e.xlarge", 48 * 10**9),
        ("ml.g6e.2xlarge", 48 * 10**9),
        ("ml.g6e.8xlarge", 48 * 10**9),
        ("ml.g6e.16xlarge", 48 * 10**9),
    ),
    headroom_ratio=0.0,
    headroom_min_bytes=20 * 10**9,
    upscale_family="seedvr2",
)

#: ``model_type`` -> the Segment Anything family ``sam-serving`` serves it as.
SEGMENTATION_FAMILIES: Mapping[str, str] = {
    "sam2": "sam2",
    "sam2_video": "sam2",
    "sam3": "sam3",
    "sam3_video": "sam3",
}
#: Files a family needs beyond the profile's ``required`` (SAM 3 reads a text tokenizer).
SEGMENTATION_FAMILY_FILES: Mapping[str, tuple[str, ...]] = {
    "sam2": ("preprocessor_config.json",),
    "sam3": ("tokenizer.json", "tokenizer_config.json"),
}

#: A ControlNet companion of a ``diffusers-async`` model (a catalog entry's ``companions:``): one
#: repository holding a ``config.json`` and safetensors, staged under ``controlnet/`` beside the
#: base model. Its weights add to the base's for the fit. Never an admin import and not in
#: ``PROFILES``: it is vetted only as a companion (:func:`vet_companion`).
DIFFUSERS_CONTROLNET = Profile(
    profile_id="diffusers-controlnet",
    weights=("diffusion_pytorch_model*.safetensors",),
    files=("config.json", "diffusion_pytorch_model.safetensors.index.json"),
    required=("config.json",),
    diffusers_controlnets=frozenset({"FluxControlNetModel"}),
)
#: The LoRA adapter companion of a ``diffusers-video-async`` MiniMax-H3 model: one named
#: safetensors file of ``lightx2v/Minimax-h3-Turbo`` (the 8-step FL2VA adapter in diffusers'
#: key format), staged under ``lora/``. Only this file is selectable, so the repository's other
#: 24 adapters (ComfyUI key format, 4-step, fp8, reference-to-video) are never staged.
#: Must equal ``hf-diffusers-serving``'s ``H3_LORA_FILE`` (a test pins it).
H3_LORA_FILE = "minimax_h3_fl2v_turbo_8step_v1.2_768p_bf16.safetensors"
MINIMAX_H3_LORA = Profile(
    profile_id="minimax-h3-lora",
    weights=(H3_LORA_FILE,),
    files=(),
    required=(H3_LORA_FILE,),
)
#: The directory each companion kind is staged under (the catalog's ``mount``) and its profile.
COMPANION_PROFILES: Mapping[str, Profile] = {
    "controlnet": DIFFUSERS_CONTROLNET,
    "lora": MINIMAX_H3_LORA,
}

PROFILES: Mapping[str, Profile] = {
    DIFFUSERS_ASYNC.profile_id: DIFFUSERS_ASYNC,
    DIFFUSERS_VIDEO_ASYNC.profile_id: DIFFUSERS_VIDEO_ASYNC,
    VLLM_ASYNC.profile_id: VLLM_ASYNC,
    TEI_ASYNC.profile_id: TEI_ASYNC,
    ONNX_ASR_LAMBDA.profile_id: ONNX_ASR_LAMBDA,
    ONNX_VISION_LAMBDA.profile_id: ONNX_VISION_LAMBDA,
    SAM_ASYNC.profile_id: SAM_ASYNC,
    SEEDVR_ASYNC.profile_id: SEEDVR_ASYNC,
}


@dataclass(frozen=True)
class SelectedFile:
    path: str
    size: int
    lfs: bool
    #: LFS: ``lfs.sha256``. Non-LFS: unknown until the bytes are hashed (``None``).
    sha256: str | None
    #: Git blob SHA-1 (``blobId``), what a non-LFS file is verified against.
    git_sha1: str

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"file": self.path, "size": self.size, "lfs": self.lfs}
        if self.sha256:
            out["sha256"] = self.sha256
        if not self.lfs:
            out["git_sha1"] = self.git_sha1
        return out


@dataclass(frozen=True)
class LicenseOverride:
    """A reviewed catalog decision for a Hub ``other`` license. Never for admin imports."""

    license_name: str
    spdx: str
    decision: str
    reviewer: str
    mr: str


@dataclass(frozen=True)
class ScanReview:
    """A reviewed catalog decision to import a repository the Hub has not finished scanning.

    refuses an import whose Hub security scan is incomplete. Some publishers' repositories
    are never scanned (every ``facebook/sam2*`` checkpoint reports ``scansDone: false``), so a
    reviewer may accept one for a catalog entry, never an admin import, when the publisher is
    in ``SCAN_REVIEW_OWNERS`` and every staged file is a format that cannot run code. The rest
    of vetting still applies: safetensors headers, SHA-256 pins, no Python, no remote code.
    """

    decision: str
    reviewer: str
    mr: str


#: Publishers whose unscanned repositories a reviewed catalog entry may import (approved
#: 2026-11-20). Widening it is a review decision, not configuration.
SCAN_REVIEW_OWNERS = frozenset(
    {
        "facebook",
        "Qwen",
        "Wan-AI",
        "InstantX",
        "Shakker-Labs",
        "lightx2v",
        "black-forest-labs",
        "Lightricks",
    }
)
#: What a reviewed unscanned import may stage: weights that hold only tensors, and data files.
#: ``.jinja`` is a tokenizer chat template: text that transformers renders in an immutable
#: sandbox (Qwen-Image stages one); it cannot import or call anything.
SCAN_REVIEW_SUFFIXES = (".safetensors", ".json", ".txt", ".jinja")


@dataclass
class Vetting:
    """The outcome. ``passed`` is true only when ``refusals`` is empty."""

    repo: str
    revision: str
    profile: str
    rules_version: str = RULES_VERSION
    license: str | None = None
    gated: bool = False
    selected: list[SelectedFile] = field(default_factory=list)
    weight_bytes: int = 0
    fit: dict[str, int] = field(default_factory=dict)
    #: The vector width a transformers embedding profile serves (``config.json``).
    embedding_dim: int | None = None
    #: A vision profile's ``{task, numLabels}``, from the Hub pipeline tag and ``config.json``.
    vision: dict[str, Any] = field(default_factory=dict)
    #: A text-generation profile's ``{contextLength}``, from ``config.json``.
    text: dict[str, Any] = field(default_factory=dict)
    #: A segmentation profile's ``{family}`` (``sam2`` or ``sam3``), from ``config.json``.
    segmentation: dict[str, Any] = field(default_factory=dict)
    #: An upscaling profile's ``{family}`` (``seedvr2``): fixed by the profile.
    upscale: dict[str, Any] = field(default_factory=dict)
    refusals: list[Refusal] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.refusals

    def as_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "revision": self.revision,
            "profile": self.profile,
            "rulesVersion": self.rules_version,
            "passed": self.passed,
            "license": self.license,
            "gated": self.gated,
            "files": [f.as_dict() for f in self.selected],
            "weightBytes": self.weight_bytes,
            "fit": self.fit,
            **({"embeddingDim": self.embedding_dim} if self.embedding_dim else {}),
            **({"vision": self.vision} if self.vision else {}),
            **({"text": self.text} if self.text else {}),
            **({"segmentation": self.segmentation} if self.segmentation else {}),
            **({"upscale": self.upscale} if self.upscale else {}),
            "refusals": [r.as_dict() for r in self.refusals],
        }


# ── ──────────────────────────────────────────────────────────────────


def check_repo_id(repo: str, revision: str) -> None:
    if not isinstance(repo, str) or not REPO_PATTERN.fullmatch(repo):
        raise Refusal(
            "REPO_ID_INVALID",
            "R9.1",
            f"repository {repo!r} is not owner/name in the allowed form",
        )
    if ".." in repo or "--" in repo:
        raise Refusal(
            "REPO_ID_INVALID", "R9.1", f"repository {repo!r} contains '..' or '--'"
        )
    if not isinstance(revision, str) or not COMMIT_PATTERN.fullmatch(revision):
        raise Refusal(
            "REPO_ID_INVALID",
            "R9.1",
            "the revision must be a full 40-character commit SHA",
        )


def api_path(repo: str, revision: str) -> str:
    """The Hub API path, with owner and name URL-encoded as separate segments."""
    from urllib.parse import quote

    check_repo_id(repo, revision)
    owner, name = repo.split("/")
    return (
        f"/api/models/{quote(owner, safe='')}/{quote(name, safe='')}/revision/{revision}"
        "?blobs=true&securityStatus=true"
    )


# ── ──────────────────────────────────────────────────────────────────


def resolve_license(
    api: Mapping[str, Any], override: LicenseOverride | None, repo: str | None = None
) -> str:
    raw = (api.get("cardData") or {}).get("license")
    if isinstance(raw, list):
        raise Refusal(
            "LICENSE_UNMAPPED",
            "R9.4",
            f"the model card lists several licenses: {raw!r}",
        )
    hub = str(raw or "").strip().lower()
    if hub in OVERRIDE_ONLY:
        if override is None:
            raise Refusal(
                "LICENSE_OVERRIDE_REQUIRED",
                "R9.4",
                f"license '{hub}' needs a reviewed catalog license_override",
            )
        if override.spdx not in ALLOWED_LICENSES:
            raise Refusal(
                "LICENSE_NOT_ALLOWED",
                "R9.4",
                f"override license {override.spdx} is not allowed",
            )
        scoped = SCOPED_LICENSES.get(override.spdx)
        if scoped is not None and repo not in scoped:
            raise Refusal(
                "LICENSE_NOT_ALLOWED",
                "R9.4",
                f"override license {override.spdx} is approved only for {sorted(scoped)}",
            )
        return override.spdx
    spdx = HF_TO_SPDX.get(hub)
    if spdx is None:
        raise Refusal(
            "LICENSE_UNMAPPED",
            "R9.4",
            f"license {hub or '(none)'!r} has no approved SPDX mapping",
        )
    if spdx not in ALLOWED_LICENSES:
        raise Refusal("LICENSE_NOT_ALLOWED", "R9.4", f"license {spdx} is not allowed")
    return spdx


def _check_scan_review(
    repo: str,
    scan: Mapping[str, Any],
    selected: list[SelectedFile],
    review: ScanReview | None,
) -> list[Refusal]:
    """An incomplete Hub scan: refused unless a reviewed entry accepts it under the rules."""
    if review is None:
        return [
            Refusal("SECURITY_SCAN", "R9.3", "the Hub security scan is not complete")
        ]
    owner = repo.split("/", 1)[0]
    if owner not in SCAN_REVIEW_OWNERS:
        return [
            Refusal(
                "SECURITY_SCAN",
                "R9.3",
                f"the Hub scan is not complete and {owner} is not a publisher whose "
                "unscanned repositories may be reviewed",
            )
        ]
    flagged = {str((x or {}).get("path", x)) for x in scan.get("filesWithIssues") or []}
    staged_flagged = sorted(flagged & {f.path for f in selected})
    if staged_flagged:
        return [
            Refusal(
                "SECURITY_SCAN", "R9.3", f"the Hub scan flagged {staged_flagged[:3]}"
            )
        ]
    unsafe = sorted(
        f.path for f in selected if not f.path.endswith(SCAN_REVIEW_SUFFIXES)
    )
    if unsafe:
        return [
            Refusal(
                "SECURITY_SCAN",
                "R9.3",
                f"an unscanned import stages safetensors and data files only, not {unsafe[:3]}",
            )
        ]
    return []


#: A modular pipeline's components are loaded whole onto one GPU, never split by layer. The
#: marker is the file only such a repository carries (MiniMax-H3 has a second, audio scheduler).
UNSPLITTABLE_MARKER = "audio_scheduler/scheduler_config.json"
UNSPLITTABLE_COMPONENTS = ("transformer", "text_encoder")


def unsplittable_gpu_floor(files: Iterable[tuple[str, int]], headroom_min_bytes: int) -> int:
    """The memory one GPU needs for a modular pipeline, or 0 for any other model.

    ``files`` are ``(path, size)`` of the selected files. The largest of the transformer and the
    text encoder must fit one GPU together with the video headroom (activations and the VAE
    decode). Must equal ``hub_package.unsplittable_gpu_floor`` (a test pins the two).
    """
    sizes: dict[str, int] = {}
    marker = False
    for path, size in files:
        marker = marker or path == UNSPLITTABLE_MARKER
        top = path.split("/", 1)[0]
        if top in UNSPLITTABLE_COMPONENTS and path.endswith(".safetensors"):
            sizes[top] = sizes.get(top, 0) + size
    if not marker or not sizes:
        return 0
    return max(sizes.values()) + headroom_min_bytes


# ── selection ────────────────────────────────────────────────


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


#: Boolean pipeline settings ``model_index.json`` may carry beside its components (SDXL's
#: ``force_zeros_for_empty_prompt``). Must equal ``hf-diffusers-serving``'s list (a test pins it).
DIFFUSERS_PIPELINE_SETTINGS = frozenset(
    {
        "force_zeros_for_empty_prompt",
        "requires_aesthetics_score",
        "is_distilled",
        # Wan 2.2 TI2V: the transformer takes one timestep per latent token.
        "expand_timesteps",
    }
)
#: Numeric pipeline settings ``model_index.json`` may carry (a number in [0, 1]): the Wan 2.2
#: A14B boundary between its two experts. Must equal ``hf-diffusers-serving``'s list.
DIFFUSERS_NUMERIC_SETTINGS = frozenset({"boundary_ratio"})

#: Modular diffusers pipelines: the ``_class_name`` and the ``_blocks_class_name`` it must carry.
#: The serving image builds the blocks itself from this table; the repository never names code.
#: Must equal ``hf-diffusers-serving``'s ``MODULAR_BLOCKS`` (a test pins it).
DIFFUSERS_MODULAR_BLOCKS = {"MiniMaxH3ModularPipeline": "MiniMaxH3Blocks"}
#: The keys of a modular ``model_index.json`` component's loading spec (the third list item).
#: Only their shape is checked: the image never reads ``pretrained_model_name_or_path`` (it loads
#: every component from the staged directory by name).
MODULAR_SPEC_KEYS = frozenset(
    {"type_hint", "pretrained_model_name_or_path", "subfolder", "variant", "revision"}
)

#: diffusers weight variants (``<name>.<variant>.safetensors``).
WEIGHT_VARIANTS = ("fp16", "bf16", "fp32")


def _variant_copy(path: str, by_path: Mapping[str, Any]) -> bool:
    """Whether ``path`` is a precision variant of a file the repository also has canonically."""
    for variant in WEIGHT_VARIANTS:
        for suffix in (".safetensors", ".safetensors.index.json"):
            tail = f".{variant}{suffix}"
            if path.endswith(tail) and path[: -len(tail)] + suffix in by_path:
                return True
    return False


def select_files(
    siblings: list[Mapping[str, Any]],
    profile: Profile,
    only_files: Collection[str] | None = None,
) -> tuple[list[SelectedFile], list[Refusal]]:
    """The profile's subset of the repository, and why any part of it is refused.

    ``only_files`` are the paths the catalog entry names. A profile with ``one_of`` stages the
    one alternative among them and refuses any other count.
    """
    refusals: list[Refusal] = []
    by_path = {str(s.get("rfilename")): s for s in siblings}
    selected: list[SelectedFile] = []
    for path, s in sorted(by_path.items()):
        if _variant_copy(path, by_path):
            # ``unet/x.fp16.safetensors`` beside ``unet/x.safetensors``: the same weights in
            # another precision. The canonical file is staged; the copy would double the
            # download and is never loaded (the image loads without a variant).
            continue
        norm = posixpath.normpath(path)
        if norm != path or path.startswith("/") or ".." in path.split("/"):
            refusals.append(
                Refusal(
                    "FILE_NOT_ALLOWED",
                    "R9.2",
                    f"{path!r} is not a normalized relative path",
                )
            )
            continue
        if _matches(path, profile.exclude):
            continue
        if path in profile.one_of and path not in (only_files or ()):
            continue
        is_weight = _matches(path, profile.weights)
        if not (is_weight or _matches(path, profile.files)):
            continue
        if is_weight and not path.endswith(WEIGHT_SUFFIXES):
            refusals.append(
                Refusal(
                    "FILE_NOT_ALLOWED",
                    "R9.2",
                    f"{path} is not a safetensors, ONNX or GGUF weight",
                )
            )
            continue
        lfs = s.get("lfs") or None
        selected.append(
            SelectedFile(
                path=path,
                size=int(s.get("size") or 0),
                lfs=bool(lfs),
                sha256=(lfs or {}).get("sha256"),
                git_sha1=str(s.get("blobId") or ""),
            )
        )
    if profile.one_of:
        chosen = [p for p in profile.one_of if p in (only_files or ())]
        if len(chosen) != 1:
            refusals.append(
                Refusal(
                    "FILE_NOT_ALLOWED",
                    "R9.2",
                    f"the profile stages exactly one of {list(profile.one_of)}; "
                    f"the entry names {chosen}",
                )
            )
        elif chosen[0] not in by_path:
            refusals.append(
                Refusal(
                    "FILE_MISSING",
                    "R9.2",
                    f"the profile needs {chosen[0]}, which the repository lacks",
                )
            )
    for req in profile.required:
        if req not in by_path:
            refusals.append(
                Refusal(
                    "FILE_MISSING",
                    "R9.2",
                    f"the profile needs {req}, which the repository lacks",
                )
            )
    if not any(f.path.endswith(WEIGHT_SUFFIXES) for f in selected):
        pickles = [p for p in by_path if p.endswith(PICKLE_SUFFIXES)]
        if pickles:
            refusals.append(
                Refusal(
                    "PICKLE_ONLY",
                    "R9.2",
                    f"the weights are pickle-based only ({', '.join(sorted(pickles)[:3])})",
                )
            )
        else:
            refusals.append(
                Refusal(
                    "FILE_MISSING",
                    "R9.2",
                    "no safetensors, ONNX or GGUF weight is selected",
                )
            )
    for f in selected:
        if f.path.endswith(".py"):
            refusals.append(Refusal("REMOTE_CODE", "R9.6", f"{f.path} is Python code"))
        if f.lfs and not f.sha256:
            refusals.append(
                Refusal("HASH_MISMATCH", "R9.8", f"{f.path} has no lfs.sha256")
            )
        if not f.lfs and not re.fullmatch(r"[0-9a-f]{40}", f.git_sha1):
            refusals.append(
                Refusal("HASH_MISMATCH", "R9.8", f"{f.path} has no blob SHA-1")
            )
    _check_shard_indexes(selected, by_path, refusals)
    return selected, refusals


def _check_shard_indexes(
    selected: list[SelectedFile], by_path: Mapping[str, Any], refusals: list[Refusal]
) -> None:
    """Every shard a ``*.safetensors.index.json`` names must itself be selected.

    The index content is checked in :func:`check_json_files`; here only the shard file names
    the Hub lists (``<prefix>-NNNNN-of-NNNNN.safetensors``) are matched to their index.
    """
    names = {f.path for f in selected}
    for f in selected:
        if not f.path.endswith(".safetensors.index.json"):
            continue
        stem = f.path[: -len(".index.json")][: -len(".safetensors")]
        shards = [
            p
            for p in by_path
            if p.startswith(stem + "-") and p.endswith(".safetensors")
        ]
        missing = [p for p in shards if p not in names]
        if missing:
            refusals.append(
                Refusal(
                    "FILE_NOT_ALLOWED",
                    "R9.2",
                    f"shards of {f.path} are not selected: {missing[:3]}",
                )
            )


# ── code in configs; diffusers allowlist ────────────────────────────


def check_json_files(
    contents: Mapping[str, bytes], selected: list[SelectedFile], profile: Profile
) -> list[Refusal]:
    """Parse every selected JSON file the caller read, refuse ``auto_map`` and off-list classes."""
    refusals: list[Refusal] = []
    names = {f.path for f in selected}
    for path, raw in sorted(contents.items()):
        if path not in names:
            refusals.append(
                Refusal(
                    "FILE_NOT_ALLOWED", "R9.2", f"{path} was read but is not selected"
                )
            )
            continue
        if not path.endswith(".json"):
            continue
        try:
            doc = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            refusals.append(
                Refusal("WEIGHT_HEADER_INVALID", "R9.2", f"{path} is not JSON: {exc}")
            )
            continue
        if _has_auto_map(doc):
            refusals.append(
                Refusal(
                    "REMOTE_CODE", "R9.6", f"{path} declares auto_map (remote code)"
                )
            )
        if path.endswith(".safetensors.index.json"):
            shards = (
                set((doc.get("weight_map") or {}).values())
                if isinstance(doc, dict)
                else set()
            )
            base = posixpath.dirname(path)
            for shard in sorted(shards):
                target = posixpath.normpath(posixpath.join(base, shard))
                if target not in names:
                    refusals.append(
                        Refusal(
                            "FILE_NOT_ALLOWED",
                            "R9.2",
                            f"{path} names an unselected shard {shard}",
                        )
                    )
    if profile.diffusers_controlnets and not profile.diffusers_pipelines:
        refusals.extend(check_controlnet_config(contents.get("config.json"), profile))
    index = contents.get("model_index.json")
    if profile.diffusers_pipelines and index is not None:
        refusals.extend(check_diffusers_index(index, profile))
    # Only with the file contents: the preflight's first pass vets the API response alone and
    # reads the files afterwards (its refusals are merged into the second pass's).
    if profile.architectures and contents:
        refusals.extend(check_architectures(contents.get("config.json"), profile))
    return refusals


def prune_unreferenced_weights(
    selected: list[SelectedFile], contents: Mapping[str, bytes]
) -> list[SelectedFile]:
    """Drop weight files a read ``*.safetensors.index.json`` does not name.

    Some repositories keep two copies of a component's weights in one folder (LTX-2.5's
    ``transformer/`` holds a 4-shard and an 8-shard set, ``connectors/`` a single file beside
    its shards). diffusers loads what the index names, so the rest is dead weight: it would
    double the download, the storage and the fit. Only files of the index's own stem in its
    own folder are dropped; the first pass (API response alone) has no index to read.
    """
    dropped: set[str] = set()
    names = {f.path for f in selected}
    for path, raw in contents.items():
        if not path.endswith(".safetensors.index.json") or path not in names:
            continue
        try:
            named = set((json.loads(raw).get("weight_map") or {}).values())
        except (ValueError, UnicodeDecodeError, AttributeError):
            continue  # reported by check_json_files
        base = posixpath.dirname(path)
        stem = posixpath.basename(path)[: -len(".safetensors.index.json")]
        keep = {posixpath.normpath(posixpath.join(base, str(n))) for n in named}
        for f in selected:
            if (
                posixpath.dirname(f.path) == base
                and f.path.endswith(".safetensors")
                and posixpath.basename(f.path).startswith(stem)
                and f.path not in keep
            ):
                dropped.add(f.path)
    return [f for f in selected if f.path not in dropped]


def check_controlnet_config(raw: bytes | None, profile: Profile) -> list[Refusal]:
    """A ControlNet's ``config.json``: an allowlisted model class and a sane ``num_mode``.

    Mirrors ``hf-diffusers-serving``'s ``check_controlnet_dir`` so a repository the image would
    refuse is refused at vetting.
    """
    if raw is None:
        return []  # the first pass vets the API response alone
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []  # reported as WEIGHT_HEADER_INVALID above
    cls = doc.get("_class_name") if isinstance(doc, dict) else None
    if cls not in profile.diffusers_controlnets:
        return [
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                f"controlnet class {cls!r} is not one of {sorted(profile.diffusers_controlnets)}",
            )
        ]
    modes = doc.get("num_mode")
    if modes is not None and (isinstance(modes, bool) or not isinstance(modes, int) or modes < 1):
        return [Refusal("REMOTE_CODE", "R9.6", f"controlnet num_mode {modes!r} is not positive")]
    return []


def check_architectures(raw: bytes | None, profile: Profile) -> list[Refusal]:
    """``config.json`` must name exactly one reviewed architecture and a ``hidden_size``."""
    if raw is None:
        return [Refusal("FILE_MISSING", "R9.2", "config.json was not read")]
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []  # reported as WEIGHT_HEADER_INVALID above
    archs = doc.get("architectures") if isinstance(doc, dict) else None
    if (
        not isinstance(archs, list)
        or len(archs) != 1
        or archs[0] not in profile.architectures
    ):
        return [
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                f"config.json architectures {archs!r} is not one of {sorted(profile.architectures)}",
            )
        ]
    if profile.embedding and embedding_dim(raw) is None:
        return [
            Refusal("REMOTE_CODE", "R9.6", "config.json has no positive hidden_size")
        ]
    return []


def _check_segmentation(
    api: Mapping[str, Any],
    contents: Mapping[str, bytes] | None,
    profile: Profile,
    out: Vetting,
) -> list[Refusal]:
    """A Segment Anything checkpoint: the Hub task, the config's model type and its files."""
    task = api.get("pipeline_tag")
    if task != "mask-generation":
        return [
            Refusal(
                "FILE_NOT_ALLOWED",
                "R10.2",
                f"the repository's task {task!r} is not mask-generation",
            )
        ]
    raw = (contents or {}).get("config.json")
    if raw is None:
        return []  # reported by check_architectures
    try:
        doc = json.loads(raw)
        model_type = doc.get("model_type")
        archs = doc.get("architectures") or []
    except (ValueError, UnicodeDecodeError, AttributeError):
        return []
    family = SEGMENTATION_FAMILIES.get(model_type)
    if model_type not in profile.segmentation_model_types or family is None:
        return [
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                f"config.json model_type {model_type!r} is not one of "
                f"{sorted(profile.segmentation_model_types)}",
            )
        ]
    if not all(str(a).lower().startswith(family) for a in archs):
        return [
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                f"config.json architectures {archs!r} do not match model_type {model_type!r}",
            )
        ]
    selected = {f.path for f in out.selected}
    missing = [f for f in SEGMENTATION_FAMILY_FILES[family] if f not in selected]
    if missing:
        return [
            Refusal(
                "FILE_MISSING",
                "R9.2",
                f"a {family} checkpoint needs {', '.join(missing)}, which the repository lacks",
            )
        ]
    out.segmentation = {"family": family}
    return []


def _check_text_generation(
    api: Mapping[str, Any], contents: Mapping[str, bytes] | None, out: Vetting
) -> list[Refusal]:
    """A chat model: the Hub task, a chat template and a context length."""
    task = api.get("pipeline_tag")
    if task != "text-generation":
        return [
            Refusal(
                "FILE_NOT_ALLOWED",
                "R10.3",
                f"the repository's task {task!r} is not 'text-generation'",
            )
        ]
    if not contents:
        return []  # the first pass vets the API response alone
    refusals: list[Refusal] = []
    try:
        tok = json.loads(contents.get("tokenizer_config.json") or b"")
    except (ValueError, UnicodeDecodeError):
        tok = None  # reported as WEIGHT_HEADER_INVALID above
    template = tok.get("chat_template") if isinstance(tok, dict) else None
    if not (isinstance(template, str) and template.strip()):
        refusals.append(
            Refusal(
                "FILE_MISSING",
                "R10.3",
                "tokenizer_config.json has no chat_template: the model is not a chat model",
            )
        )
    length = context_length(contents.get("config.json"))
    if length is None:
        refusals.append(
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                "config.json has no positive max_position_embeddings",
            )
        )
    else:
        out.text = {"contextLength": length}
    return refusals


def context_length(raw: bytes | None) -> int | None:
    """``max_position_embeddings`` from ``config.json``: the longest context the model takes."""
    try:
        size = json.loads(raw or b"").get("max_position_embeddings")
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    if isinstance(size, int) and not isinstance(size, bool) and 0 < size <= 10_000_000:
        return size
    return None


def num_labels(raw: bytes | None) -> int | None:
    """The label count ``config.json``'s ``id2label`` names: what the logits are indexed by."""
    try:
        labels = json.loads(raw or b"").get("id2label")
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    return len(labels) if isinstance(labels, dict) and labels else None


def embedding_dim(raw: bytes | None) -> int | None:
    """``hidden_size`` from ``config.json``: the width TEI's pooled output has."""
    try:
        size = json.loads(raw or b"").get("hidden_size")
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    return (
        size
        if isinstance(size, int) and not isinstance(size, bool) and size > 0
        else None
    )


def _has_auto_map(doc: Any) -> bool:
    if isinstance(doc, dict):
        return "auto_map" in doc or any(_has_auto_map(v) for v in doc.values())
    if isinstance(doc, list):
        return any(_has_auto_map(v) for v in doc)
    return False


def check_diffusers_index(raw: bytes, profile: Profile) -> list[Refusal]:
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        return [
            Refusal(
                "WEIGHT_HEADER_INVALID", "R9.2", f"model_index.json is not JSON: {exc}"
            )
        ]
    refusals: list[Refusal] = []
    cls = doc.get("_class_name")
    if cls not in profile.diffusers_pipelines:
        refusals.append(
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                f"diffusers pipeline {cls!r} is not on the image allowlist",
            )
        )
    modular = cls in DIFFUSERS_MODULAR_BLOCKS
    if modular and doc.get("_blocks_class_name") != DIFFUSERS_MODULAR_BLOCKS[cls]:
        refusals.append(
            Refusal(
                "REMOTE_CODE",
                "R9.6",
                f"modular pipeline blocks {doc.get('_blocks_class_name')!r} are not "
                f"{DIFFUSERS_MODULAR_BLOCKS[cls]!r}",
            )
        )
    for name, value in sorted(doc.items()):
        if name.startswith("_"):
            continue
        if value is None or value == [None, None]:
            continue
        if name in DIFFUSERS_PIPELINE_SETTINGS:
            # A pipeline constructor flag, not a component: it names no code.
            if not isinstance(value, bool):
                refusals.append(
                    Refusal(
                        "REMOTE_CODE",
                        "R9.6",
                        f"pipeline setting {name} is not a boolean",
                    )
                )
            continue
        if name in DIFFUSERS_NUMERIC_SETTINGS:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 <= value <= 1
            ):
                refusals.append(
                    Refusal(
                        "REMOTE_CODE",
                        "R9.6",
                        f"pipeline setting {name} is not a number in [0, 1]",
                    )
                )
            continue
        if modular and isinstance(value, list) and len(value) == 3:
            # [library, class, loading spec]: a modular index's component. The spec is data.
            spec = value[2]
            if not (
                isinstance(spec, dict)
                and set(spec) <= MODULAR_SPEC_KEYS
                and all(v is None or isinstance(v, (str, list, dict)) for v in spec.values())
            ):
                refusals.append(
                    Refusal(
                        "REMOTE_CODE",
                        "R9.6",
                        f"component {name} has a loading spec outside {sorted(MODULAR_SPEC_KEYS)}",
                    )
                )
            value = value[:2]
        if not (
            isinstance(value, list)
            and len(value) == 2
            and all(isinstance(v, str) for v in value)
        ):
            refusals.append(
                Refusal(
                    "REMOTE_CODE",
                    "R9.6",
                    f"component {name} is not a [library, class] pair",
                )
            )
            continue
        if tuple(value) not in profile.diffusers_components:
            refusals.append(
                Refusal(
                    "REMOTE_CODE",
                    "R9.6",
                    f"component {name} {value[0]}.{value[1]} is not on the image allowlist",
                )
            )
    return refusals


# ── weight headers; ONNX external data ──────────────────────────────


def check_weight_header(path: str, head: bytes, size: int) -> None:
    """Validate the first bytes of a downloaded weight file."""
    if path.endswith(".safetensors"):
        if len(head) < 8:
            raise Refusal(
                "WEIGHT_HEADER_INVALID",
                "R9.2",
                f"{path}: shorter than the safetensors length prefix",
            )
        n = int.from_bytes(head[:8], "little")
        if n <= 0 or n > 100 * 1024 * 1024 or 8 + n > size:
            raise Refusal(
                "WEIGHT_HEADER_INVALID",
                "R9.2",
                f"{path}: header length {n} is not plausible",
            )
        if len(head) < 8 + n:
            raise Refusal(
                "WEIGHT_HEADER_INVALID", "R9.2", f"{path}: header is truncated"
            )
        try:
            header = json.loads(head[8 : 8 + n])
        except ValueError as exc:
            raise Refusal(
                "WEIGHT_HEADER_INVALID", "R9.2", f"{path}: header is not JSON ({exc})"
            ) from exc
        if not isinstance(header, dict):
            raise Refusal(
                "WEIGHT_HEADER_INVALID", "R9.2", f"{path}: header is not a JSON object"
            )
        for key, meta in header.items():
            if key == "__metadata__":
                continue
            if not (
                isinstance(meta, dict)
                and {"dtype", "shape", "data_offsets"} <= meta.keys()
            ):
                raise Refusal(
                    "WEIGHT_HEADER_INVALID",
                    "R9.2",
                    f"{path}: tensor {key!r} has no dtype/shape/offsets",
                )
    elif path.endswith(".gguf"):
        if head[:4] != b"GGUF" or int.from_bytes(head[4:8], "little") not in (1, 2, 3):
            raise Refusal(
                "WEIGHT_HEADER_INVALID", "R9.2", f"{path}: not a GGUF v1-3 file"
            )
    elif path.endswith(".onnx"):
        # ModelProto field 1 (ir_version) is a varint: tag 0x08. Full parsing is in
        # check_onnx_external_data, which the staging build runs with onnx installed.
        if not head or head[0] != 0x08:
            raise Refusal(
                "WEIGHT_HEADER_INVALID", "R9.2", f"{path}: not an ONNX ModelProto"
            )


def check_onnx_external_data(
    model_path: str, locations: Iterable[str], selected: Iterable[str], *, allowed: bool
) -> list[Refusal]:
    """Every ``external_data.location`` must name a selected file next to the model."""
    locs = list(locations)
    if locs and not allowed:
        return [
            Refusal(
                "ONNX_EXTERNAL_DATA_INVALID",
                "R9.2",
                f"{model_path}: the profile forbids external data",
            )
        ]
    names = set(selected)
    base = posixpath.dirname(model_path)
    refusals: list[Refusal] = []
    for loc in locs:
        if (
            not loc
            or "\\" in loc
            or "://" in loc
            or ":" in loc.split("/")[0]
            or loc.startswith("/")
            or ".." in loc.split("/")
            or posixpath.normpath(loc) != loc
        ):
            refusals.append(
                Refusal(
                    "ONNX_EXTERNAL_DATA_INVALID",
                    "R9.2",
                    f"{model_path}: location {loc!r} is not a normalized relative path",
                )
            )
            continue
        target = posixpath.join(base, loc) if base else loc
        if target not in names:
            refusals.append(
                Refusal(
                    "ONNX_EXTERNAL_DATA_INVALID",
                    "R9.2",
                    f"{model_path}: {loc!r} is not a selected file",
                )
            )
    return refusals


# ── ──────────────────────────────────────────────────────────────────


class StreamingVerifier:
    """Hash a file while it streams: SHA-256 always, Git blob SHA-1 for non-LFS."""

    def __init__(self, f: SelectedFile) -> None:
        self.file = f
        self._sha256 = hashlib.sha256()
        self._sha1 = None if f.lfs else hashlib.sha1(b"blob %d\0" % f.size)
        self._seen = 0

    def update(self, chunk: bytes) -> None:
        self._seen += len(chunk)
        self._sha256.update(chunk)
        if self._sha1 is not None:
            self._sha1.update(chunk)

    def finish(self) -> str:
        """Return the SHA-256, or raise ``HASH_MISMATCH`` naming what differed."""
        f = self.file
        if self._seen != f.size:
            raise Refusal(
                "HASH_MISMATCH",
                "R9.8",
                f"{f.path}: {self._seen} bytes, expected {f.size}",
            )
        sha256 = self._sha256.hexdigest()
        if f.lfs:
            if sha256 != f.sha256:
                raise Refusal(
                    "HASH_MISMATCH",
                    "R9.8",
                    f"{f.path}: SHA-256 {sha256} != lfs.sha256 {f.sha256}",
                )
        elif self._sha1 is not None and self._sha1.hexdigest() != f.git_sha1:
            raise Refusal(
                "HASH_MISMATCH",
                "R9.8",
                f"{f.path}: blob SHA-1 {self._sha1.hexdigest()} != {f.git_sha1}",
            )
        return sha256


def verify_file(f: SelectedFile, content: bytes) -> str:
    v = StreamingVerifier(f)
    v.update(content)
    return v.finish()


# ── the whole check ───────────────────────────────────────────────────────


def vet_hub_model(
    *,
    repo: str,
    revision: str,
    profile: Profile | str,
    api: Mapping[str, Any],
    contents: Mapping[str, bytes] | None = None,
    has_import_token: bool = False,
    license_override: LicenseOverride | None = None,
    scan_review: ScanReview | None = None,
    extra_weight_bytes: int = 0,
    only_files: Collection[str] | None = None,
) -> Vetting:
    """Apply R9.1–to one Hub API response; collect every refusal rather than the first.

    ``only_files`` are the files the catalog entry names; a profile with alternative weight
    files (``Profile.one_of``) needs them to choose.

    ``extra_weight_bytes`` are the weights of the entry's companions (a ControlNet staged
    beside the model): they count towards the fit and ``weight_bytes`` but are not this
    repository's files.

    ``contents`` are the selected JSON/text files the caller read (they are small and needed for). The weight headers and hashes are checked on the bytes during staging.
    """
    prof = PROFILES[profile] if isinstance(profile, str) else profile
    out = Vetting(repo=repo, revision=revision, profile=prof.profile_id)
    try:
        check_repo_id(repo, revision)
        if api.get("id") != repo:
            raise Refusal(
                "REPO_ID_INVALID",
                "R9.1",
                f"the Hub's canonical id {api.get('id')!r} differs from {repo!r}",
            )
        if api.get("sha") != revision:
            raise Refusal(
                "REPO_ID_INVALID",
                "R9.1",
                f"the Hub resolved commit {api.get('sha')!r}, not {revision}",
            )
    except Refusal as r:
        out.refusals.append(r)
        return out

    if api.get("private"):
        out.refusals.append(
            Refusal(
                "REPO_ID_INVALID", "R9.1", "private repositories are not importable"
            )
        )
    gated = api.get("gated")
    out.gated = bool(gated) and gated is not False
    if out.gated and not has_import_token:
        help_ = gated_access_help(repo)
        help_["steps"].insert(
            0,
            "Set the deployment's Hub import token (Settings > Models > Hugging Face import "
            f"token). Create it at {TOKENS_URL} as a fine-grained token.",
        )
        out.refusals.append(
            Refusal(
                "GATED_NO_TOKEN",
                "R9.5",
                "the repository is gated and no Hub import token is set",
                help_,
            )
        )

    scan = api.get("securityRepoStatus") or {}
    scan_incomplete = scan.get("scansDone") is not True
    if scan_incomplete:
        pass  # decided after selection: a reviewed entry may accept it (ScanReview)
    elif scan.get("filesWithIssues"):
        flagged = [str((x or {}).get("path", x)) for x in scan["filesWithIssues"]]
        out.refusals.append(
            Refusal("SECURITY_SCAN", "R9.3", f"the Hub scan flagged {flagged[:3]}")
        )

    try:
        out.license = resolve_license(api, license_override, repo)
    except Refusal as r:
        out.refusals.append(r)

    if _has_auto_map(api.get("config") or {}):
        out.refusals.append(
            Refusal("REMOTE_CODE", "R9.6", "the repository config declares auto_map")
        )

    selected, refusals = select_files(list(api.get("siblings") or []), prof, only_files)
    if contents:
        selected = prune_unreferenced_weights(selected, contents)
    out.selected = selected
    out.refusals.extend(refusals)
    if scan_incomplete:
        out.refusals.extend(_check_scan_review(repo, scan, selected, scan_review))
    out.refusals.extend(check_json_files(contents or {}, selected, prof))

    weights = sum(f.size for f in selected if f.path.endswith(WEIGHT_SUFFIXES))
    weights += extra_weight_bytes
    out.weight_bytes = weights
    if prof.embedding:
        out.embedding_dim = embedding_dim((contents or {}).get("config.json"))
    if prof.vision_tasks:
        task = api.get("pipeline_tag")
        if task not in prof.vision_tasks:
            out.refusals.append(
                Refusal(
                    "FILE_NOT_ALLOWED",
                    "R10.2",
                    f"the repository's task {task!r} is not one of {sorted(prof.vision_tasks)}",
                )
            )
        elif contents:
            labels = num_labels((contents or {}).get("config.json"))
            if labels is None:
                out.refusals.append(
                    Refusal("REMOTE_CODE", "R9.6", "config.json has no id2label")
                )
            else:
                out.vision = {"task": task, "numLabels": labels}
    if prof.text_generation:
        out.refusals.extend(_check_text_generation(api, contents, out))
    if prof.segmentation_model_types:
        out.refusals.extend(_check_segmentation(api, contents, prof, out))
    if prof.upscale_family:
        out.upscale = {"family": prof.upscale_family}
    if prof.memory_bytes:
        need = weights + prof.headroom(weights)
        limit, instance, plan, gpus = prof.memory_bytes, None, None, 1
        for name, vram in prof.instances:
            if need <= vram:
                limit, instance, plan = vram, name, "gpu"
                break
        else:
            floor = unsplittable_gpu_floor(
                ((f.path, f.size) for f in selected), prof.headroom_min_bytes
            )
            picked = prof.plan(weights, floor) if prof.multi_gpu_instances else None
            if picked:
                plan, instance, limit, gpus = picked
                need = min(need, limit)  # offload fits by host memory, not GPU memory
        out.fit = {
            "weightBytes": weights,
            "headroomBytes": prof.headroom(weights),
            "limitBytes": limit,
        }
        if instance:
            out.fit["instanceType"] = instance
            if prof.multi_gpu_instances:
                out.fit["plan"] = plan
                out.fit["gpuCount"] = gpus
        if need > limit:
            out.refusals.append(
                Refusal(
                    "DOES_NOT_FIT",
                    "R9.7",
                    f"{weights / GIB:.1f} GiB of weights plus {prof.headroom(weights) / GIB:.1f} GiB headroom "
                    f"exceeds the profile's {prof.memory_bytes / 10**9:.0f} GB",
                )
            )
    return out


def vet_companion(
    *,
    repo: str,
    revision: str,
    mount: str,
    api: Mapping[str, Any],
    contents: Mapping[str, bytes] | None = None,
    has_import_token: bool = False,
    license_override: LicenseOverride | None = None,
    scan_review: ScanReview | None = None,
) -> Vetting:
    """Vet a catalog entry's companion repository (a ControlNet) as its ``mount`` kind."""
    profile = COMPANION_PROFILES.get(mount)
    if profile is None:
        out = Vetting(repo=repo, revision=revision, profile=f"companion:{mount}")
        out.refusals.append(
            Refusal(
                "FILE_NOT_ALLOWED",
                "R9.2",
                f"no companion kind {mount!r}; one of {sorted(COMPANION_PROFILES)}",
            )
        )
        return out
    return vet_hub_model(
        repo=repo,
        revision=revision,
        profile=profile,
        api=api,
        contents=contents,
        has_import_token=has_import_token,
        license_override=license_override,
        scan_review=scan_review,
    )


__all__ = [
    "ALLOWED_LICENSES",
    "COMPANION_PROFILES",
    "DIFFUSERS_CONTROLNET",
    "H3_LORA_FILE",
    "MINIMAX_H3_LORA",
    "SAM_ASYNC",
    "SCAN_REVIEW_OWNERS",
    "ScanReview",
    "SCOPED_LICENSES",
    "SEGMENTATION_FAMILIES",
    "DIFFUSERS_ASYNC",
    "DIFFUSERS_NUMERIC_SETTINGS",
    "DIFFUSERS_PIPELINE_SETTINGS",
    "DIFFUSERS_VIDEO_ASYNC",
    "HF_TO_SPDX",
    "PROFILES",
    "RULES_VERSION",
    "ONNX_ASR_LAMBDA",
    "ONNX_VISION_LAMBDA",
    "TEI_ASYNC",
    "VLLM_ASYNC",
    "LicenseOverride",
    "Profile",
    "Refusal",
    "SelectedFile",
    "StreamingVerifier",
    "Vetting",
    "api_path",
    "check_diffusers_index",
    "gated_access_denied",
    "gated_access_help",
    "check_controlnet_config",
    "check_json_files",
    "check_onnx_external_data",
    "prune_unreferenced_weights",
    "check_repo_id",
    "check_weight_header",
    "resolve_license",
    "select_files",
    "verify_file",
    "vet_companion",
    "vet_hub_model",
]
