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
from collections.abc import Iterable, Mapping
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
    {"Apache-2.0", "MIT", "BSD-3-Clause", "CC-BY-4.0", "LicenseRef-SAM"}
)
#: Licences approved for named repositories only, reached only through a reviewed catalog
#: override (never an admin import). Must equal ``models.runtime.manifest.SCOPED_LICENSES``.
SCOPED_LICENSES: Mapping[str, frozenset[str]] = {
    "LicenseRef-SAM": frozenset({"facebook/sam3"})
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
    memory_bytes: int = 0
    headroom_ratio: float = 0.0
    headroom_min_bytes: int = 0
    allow_onnx_external_data: bool = False
    #: Instance classes the profile may use, smallest first, with their GPU memory. Vetting
    #: picks the first one the weights and headroom fit (``fit.instanceType``); an empty tuple
    #: means ``memory_bytes`` alone (no instance choice, e.g. Lambda).
    instances: tuple[tuple[str, int], ...] = ()
    #: diffusers ``model_index.json``: allowed ``_class_name`` values and component pairs.
    diffusers_pipelines: frozenset[str] = frozenset()
    diffusers_components: frozenset[tuple[str, str]] = frozenset()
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

    def headroom(self, weights: int) -> int:
        return max(int(weights * self.headroom_ratio), self.headroom_min_bytes)


GIB = 1024**3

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
        "tokenizer*/tokenizer.json",
        "tokenizer*/tokenizer_config.json",
        "tokenizer*/special_tokens_map.json",
        "tokenizer*/vocab.json",
        "tokenizer*/merges.txt",
        "tokenizer*/spiece.model",
    ),
    required=("model_index.json",),
    memory_bytes=48 * 10**9,
    instances=(("ml.g6.2xlarge", 24 * 10**9), ("ml.g6e.xlarge", 48 * 10**9)),
    headroom_ratio=0.20,
    headroom_min_bytes=6 * 10**9,
    diffusers_pipelines=frozenset(
        {
            "FluxPipeline",
            "FluxImg2ImgPipeline",
            "StableDiffusion3Pipeline",
            "StableDiffusionXLPipeline",
        }
    ),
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

PROFILES: Mapping[str, Profile] = {
    DIFFUSERS_ASYNC.profile_id: DIFFUSERS_ASYNC,
    VLLM_ASYNC.profile_id: VLLM_ASYNC,
    TEI_ASYNC.profile_id: TEI_ASYNC,
    ONNX_ASR_LAMBDA.profile_id: ONNX_ASR_LAMBDA,
    ONNX_VISION_LAMBDA.profile_id: ONNX_VISION_LAMBDA,
    SAM_ASYNC.profile_id: SAM_ASYNC,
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
SCAN_REVIEW_OWNERS = frozenset({"facebook"})
#: What a reviewed unscanned import may stage: weights that hold only tensors, and data files.
SCAN_REVIEW_SUFFIXES = (".safetensors", ".json", ".txt")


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


# ── selection ────────────────────────────────────────────────


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


#: Boolean pipeline settings ``model_index.json`` may carry beside its components (SDXL's
#: ``force_zeros_for_empty_prompt``). Must equal ``hf-diffusers-serving``'s list (a test pins it).
DIFFUSERS_PIPELINE_SETTINGS = frozenset(
    {"force_zeros_for_empty_prompt", "requires_aesthetics_score"}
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
    siblings: list[Mapping[str, Any]], profile: Profile
) -> tuple[list[SelectedFile], list[Refusal]]:
    """The profile's subset of the repository, and why any part of it is refused."""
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
    index = contents.get("model_index.json")
    if profile.diffusers_pipelines and index is not None:
        refusals.extend(check_diffusers_index(index, profile))
    # Only with the file contents: the preflight's first pass vets the API response alone and
    # reads the files afterwards (its refusals are merged into the second pass's).
    if profile.architectures and contents:
        refusals.extend(check_architectures(contents.get("config.json"), profile))
    return refusals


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
) -> Vetting:
    """Apply R9.1–to one Hub API response; collect every refusal rather than the first.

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

    selected, refusals = select_files(list(api.get("siblings") or []), prof)
    out.selected = selected
    out.refusals.extend(refusals)
    if scan_incomplete:
        out.refusals.extend(_check_scan_review(repo, scan, selected, scan_review))
    out.refusals.extend(check_json_files(contents or {}, selected, prof))

    weights = sum(f.size for f in selected if f.path.endswith(WEIGHT_SUFFIXES))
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
    if prof.memory_bytes:
        need = weights + prof.headroom(weights)
        limit, instance = prof.memory_bytes, None
        for name, vram in prof.instances:
            if need <= vram:
                limit, instance = vram, name
                break
        out.fit = {
            "weightBytes": weights,
            "headroomBytes": prof.headroom(weights),
            "limitBytes": limit,
        }
        if instance:
            out.fit["instanceType"] = instance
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


__all__ = [
    "ALLOWED_LICENSES",
    "SAM_ASYNC",
    "SCAN_REVIEW_OWNERS",
    "ScanReview",
    "SCOPED_LICENSES",
    "SEGMENTATION_FAMILIES",
    "DIFFUSERS_ASYNC",
    "DIFFUSERS_PIPELINE_SETTINGS",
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
    "check_json_files",
    "check_onnx_external_data",
    "check_repo_id",
    "check_weight_header",
    "resolve_license",
    "select_files",
    "verify_file",
    "vet_hub_model",
]
