"""Generated ModelPackages for Hub imports.

A Hub model has no hand-written manifest. Its package is generated from two reviewed inputs:

* the passing preflight's redacted vetting result: the selected files with their SHA-256 and
  sizes, the SPDX license and the fit;
* the serving profile's template, which is code-owned: the trusted driver and its config, the
  serving image (Media Lake's own, with its class allowlist), the capability and billing.

Nothing comes from the Hub repository except weights and the small config files the profile
names, so a model card cannot pick a driver, an image, code or a capability. The same
function serves a reviewed catalog entry and an admin import; the result differs only in trust.

The generated package is an ordinary ``ModelPackage``, so staging, the finalizer and the drivers
treat it like a shipped one. Two things differ from a shipped package:

* ``metadata.version`` is the full Hub commit (a Version of a Hub installation is its commit),
  and ``metadata.model_id`` is derived from the source key (:func:`hub_model_id`);
* it lives in the runtime table, not in ``extensions/models`` (admin imports are never written to
  the repository).

Pure: no AWS imports.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .errors import ErrorCode, StateError

__all__ = [
    "DIFFUSERS_ASYNC",
    "HUB_MODEL_PREFIX",
    "ONNX_ASR_LAMBDA",
    "ONNX_VISION_LAMBDA",
    "TEI_ASYNC",
    "SAM_ASYNC",
    "VLLM_ASYNC",
    "PROFILES",
    "HubProfile",
    "generate_hub_package",
    "hub_model_id",
    "manifest_digest",
]

#: Every generated model_id starts with this; no shipped package may (G21 refuses it).
HUB_MODEL_PREFIX = "hf-"
GB = 10**9


@dataclass(frozen=True)
class InstanceFacts:
    vram_bytes: int
    #: Local NVMe the instance brings; SageMaker refuses a volume size for these.
    local_storage_bytes: int
    #: Host memory, for serving by offload (hf-diffusers-serving 1.1.0). 0: not considered.
    host_memory_bytes: int = 0


#: The instance classes a Hub profile may use (the first is still to be confirmed).
INSTANCES: Mapping[str, InstanceFacts] = {
    # 1 x L4 (24 GB), 8 vCPU, 32 GB RAM: offered in every region with SageMaker g6.
    "ml.g6.2xlarge": InstanceFacts(vram_bytes=24 * GB, local_storage_bytes=450 * GB),
    # 1 x L40S (48 GB); not offered for SageMaker endpoints in every region (eu-west-1 lacks it).
    "ml.g6e.xlarge": InstanceFacts(vram_bytes=48 * GB, local_storage_bytes=250 * GB),
    # 8 x H100 (80 GB each); the image serves on one. An admin-chosen fallback where the region
    # offers no g6e (eu-west-1): about 20 times the price, billed only while scaled up.
    "ml.p5.48xlarge": InstanceFacts(vram_bytes=80 * GB, local_storage_bytes=3_800 * GB),
    # 1 x A10G (24 GB), 128 GB RAM: serves a model larger than its GPU by offload, streaming the
    # transformer's blocks from host memory (FLUX.1-schnell: 13 to 19 s per 1024 x 1024 image).
    "ml.g5.8xlarge": InstanceFacts(
        vram_bytes=24 * GB, local_storage_bytes=900 * GB, host_memory_bytes=128 * GB
    ),
    # 1 x A10G (24 GB), 32 GB RAM: the first vllm-async instance (a 7B model in bf16 plus its
    # KV cache). Offered for SageMaker endpoints in every supported satellite region.
    "ml.g5.2xlarge": InstanceFacts(vram_bytes=24 * GB, local_storage_bytes=450 * GB),
    # 1 x A10G (24 GB), 16 GB RAM: the sam-async instance (SAM 3 in float32 is 3.4 GB).
    "ml.g5.xlarge": InstanceFacts(vram_bytes=24 * GB, local_storage_bytes=250 * GB),
    # 1 x L4 (24 GB), 16 GB RAM: sam-async's second choice.
    "ml.g6.xlarge": InstanceFacts(vram_bytes=24 * GB, local_storage_bytes=250 * GB),
    # CPU instances for tei-async: ``vram_bytes`` is the host memory the model is served from.
    # No local NVMe, so the driver sets an EBS volume (``volume_size_gb``).
    "ml.m5.xlarge": InstanceFacts(vram_bytes=16 * GB, local_storage_bytes=0),
    "ml.m5.2xlarge": InstanceFacts(vram_bytes=32 * GB, local_storage_bytes=0),
}

#: The EBS volume a CPU instance gets at least (SageMaker's own default is 30 GB).
MIN_VOLUME_GB = 30

#: Must equal ``hf-diffusers-serving`` 1.1.0's ``OFFLOAD_HOST_RATIO`` (a test pins the two).
OFFLOAD_HOST_RATIO = 1.9


@dataclass(frozen=True)
class HubProfile:
    """A code-owned serving profile template."""

    profile_id: str
    capability: str
    driver: str
    driver_version: str
    image_contract: str
    architecture: str
    image_ref: str
    instance_type: str
    billing: str
    #: Base and per-GB provisioning time; SageMaker downloads the model before health checks.
    provision_base_seconds: int
    provision_seconds_per_gb: int
    invocation_timeout_seconds: int
    scale_in_idle_minutes: int
    #: Staging space needed relative to the selected files (at least 25 % more).
    storage_ratio: float = 1.25
    #: Candidate instances, smallest first, and the vetting headroom rule. Must equal
    #: ``hub_vetting.DIFFUSERS_ASYNC`` (a test pins the two).
    instance_types: tuple[str, ...] = ()
    #: Larger instances an admin may choose instead of the fitted one (never chosen
    #: automatically: they cost far more). Vetting does not consider them.
    larger_instance_types: tuple[str, ...] = ()
    #: Instances that serve weights larger than their GPU by offload (slower, much cheaper).
    offload_instance_types: tuple[str, ...] = ()
    headroom_ratio: float = 0.20
    headroom_min_bytes: int = 6 * GB
    #: A Lambda profile's whole driver config (no instance fit): memory, timeout, storage.
    lambda_config: Mapping[str, int] | None = None
    #: Repository-path prefixes dropped from the bundle's logical paths (the image loads
    #: ``encoder_model_int8.onnx``, the repository holds ``onnx/encoder_model_int8.onnx``).
    strip_prefixes: tuple[str, ...] = ()
    #: ``spec.limits`` the package declares (``transcribe`` needs a duration cap).
    limits: Mapping[str, int] | None = None
    #: The SageMaker GPU host image (``inference_ami_version``) the serving image's CUDA needs.
    inference_ami_version: str | None = None

    def serving(self) -> dict[str, Any]:
        """How this profile runs, for a client building the placement member and the confirmation.

        ``driver`` and ``imageKey`` are the home member an install of this profile uses;
        ``kind`` is ``lambda`` or ``endpoint``. A Lambda profile adds its memory and timeout.
        """
        out: dict[str, Any] = {
            "driver": self.driver,
            "imageKey": f"{self.image_contract}#{self.architecture}",
            "kind": "lambda" if self.lambda_config is not None else "endpoint",
            "billing": self.billing,
        }
        if self.lambda_config is not None:
            out["memoryMb"] = int(self.lambda_config["memory_mb"])
            out["timeoutSeconds"] = int(self.lambda_config["timeout_seconds"])
        return out

    def fit_instance(self, weight_bytes: int) -> str | None:
        """The smallest instance the weights plus headroom fit, as vetting picks it."""
        if self.lambda_config is not None:
            return None  # a Lambda function has no instance to fit
        need = weight_bytes + max(int(weight_bytes * self.headroom_ratio), self.headroom_min_bytes)
        for name in self.instance_types or (self.instance_type,):
            if need <= INSTANCES[name].vram_bytes:
                return name
        return None

    def instance_choices(self, weight_bytes: int) -> list[str]:
        """Every instance that can serve the weights, the fitted one first.

        The GPU instances the weights plus headroom fit, then the offload instances whose host
        memory holds them (when the weights do not fit their GPU), cheapest first by listing.
        """
        if self.lambda_config is not None:
            return []
        need = weight_bytes + max(int(weight_bytes * self.headroom_ratio), self.headroom_min_bytes)
        names = [*(self.instance_types or (self.instance_type,)), *self.larger_instance_types]
        fits = [n for n in names if need <= INSTANCES[n].vram_bytes]
        offload = [
            n for n in self.offload_instance_types if self.serves_by_offload(n, weight_bytes)
        ]
        return [*fits[:1], *offload, *fits[1:]]

    def serves_by_offload(self, instance: str, weight_bytes: int) -> bool:
        facts = INSTANCES[instance]
        need = weight_bytes + max(int(weight_bytes * self.headroom_ratio), self.headroom_min_bytes)
        return (
            instance in self.offload_instance_types
            and need > facts.vram_bytes
            and weight_bytes * OFFLOAD_HOST_RATIO <= facts.host_memory_bytes
        )

    def driver_config(
        self, weight_bytes: int, total_bytes: int, instance_type: str | None = None
    ) -> dict[str, Any]:
        """The driver config; ``instance_type`` is the one vetting fitted, else the default."""
        if self.lambda_config is not None:
            return dict(self.lambda_config)
        instance_type = instance_type or self.instance_type
        facts = INSTANCES.get(instance_type)
        if facts is None:
            raise StateError(
                ErrorCode.PLACEMENT_INVALID, f"{instance_type} is not a {self.profile_id} instance"
            )
        need = math.ceil(total_bytes * self.storage_ratio)
        volume: dict[str, int] = {}
        if facts.local_storage_bytes == 0:
            volume = {"volume_size_gb": max(MIN_VOLUME_GB, math.ceil(need / GB))}
        elif need > facts.local_storage_bytes:
            raise StateError(
                ErrorCode.PLACEMENT_INVALID,
                f"{total_bytes / GB:.1f} GB of files needs {need / GB:.0f} GB of storage; "
                f"{instance_type} has {facts.local_storage_bytes / GB:.0f} GB",
            )
        timeout = self.provision_base_seconds + self.provision_seconds_per_gb * math.ceil(
            weight_bytes / GB
        )
        return {
            "instance_types": [instance_type],
            "provision_timeout_seconds": min(timeout, 7200),
            "max_capacity": 1,
            "scale_in_idle_minutes": self.scale_in_idle_minutes,
            "invocation_timeout_seconds": self.invocation_timeout_seconds,
            **volume,
            **(
                {"inference_ami_version": self.inference_ami_version}
                if self.inference_ami_version
                else {}
            ),
        }


#: ``diffusers-async``: the first Hub profile. ``hf-diffusers-serving`` lands later.
DIFFUSERS_ASYNC = HubProfile(
    profile_id="diffusers-async",
    capability="image",
    driver="sagemaker-async",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="sagemaker-serving-v1",
    architecture="amd64",
    image_ref="extensions/images/hf-diffusers-serving/1.0.0",
    instance_type="ml.g6e.xlarge",
    instance_types=("ml.g6.2xlarge", "ml.g6e.xlarge"),
    larger_instance_types=("ml.p5.48xlarge",),
    offload_instance_types=("ml.g5.8xlarge",),
    billing="instance_hour",
    provision_base_seconds=900,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=900,
    scale_in_idle_minutes=10,
)

#: ``tei-async``: text embeddings on a SageMaker async CPU endpoint with the
#: TEI CPU DLC (``tei-cpu-serving``). Instances must equal ``hub_vetting.TEI_ASYNC``.
TEI_ASYNC = HubProfile(
    profile_id="tei-async",
    capability="embed",
    driver="sagemaker-async",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="sagemaker-serving-v1",
    architecture="amd64",
    image_ref="extensions/images/tei-cpu-serving/1.0.0",
    instance_type="ml.m5.xlarge",
    instance_types=("ml.m5.xlarge", "ml.m5.2xlarge"),
    billing="instance_hour",
    provision_base_seconds=600,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=300,
    scale_in_idle_minutes=10,
    headroom_ratio=1.0,
    headroom_min_bytes=4 * GB,
)

#: ``onnx-asr-lambda``: Whisper on Lambda with the existing ``onnx-asr``
#: image, from an Optimum ONNX export the Hub hosts (``onnx-community/whisper-*``). The memory
#: and timeout are whisper-small-onnx's; the duration cap is the image's.
ONNX_ASR_LAMBDA = HubProfile(
    profile_id="onnx-asr-lambda",
    capability="transcribe",
    driver="lambda-container",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="lambda-runtime-v1",
    architecture="arm64",
    image_ref="extensions/images/onnx-asr/1.0.0",
    instance_type="lambda",
    billing="invocation_duration",
    provision_base_seconds=0,
    provision_seconds_per_gb=0,
    invocation_timeout_seconds=900,
    scale_in_idle_minutes=0,
    headroom_ratio=2.0,
    headroom_min_bytes=2 * 1024**3,
    lambda_config={"memory_mb": 4096, "timeout_seconds": 900, "ephemeral_storage_mb": 2048},
    strip_prefixes=("onnx/",),
    limits={"max_input_duration_seconds": 1200},
)

#: ``onnx-vision-lambda``: image classification and object detection on
#: Lambda with ``onnx-vision``, from an ONNX export the Hub hosts. The bundle keeps
#: ``model.onnx``, ``config.json`` (labels) and ``preprocessor_config.json``.
ONNX_VISION_LAMBDA = HubProfile(
    profile_id="onnx-vision-lambda",
    capability="vision",
    driver="lambda-container",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="lambda-runtime-v1",
    architecture="arm64",
    image_ref="extensions/images/onnx-vision/1.0.0",
    instance_type="lambda",
    billing="invocation_duration",
    provision_base_seconds=0,
    provision_seconds_per_gb=0,
    invocation_timeout_seconds=120,
    scale_in_idle_minutes=0,
    headroom_ratio=2.0,
    headroom_min_bytes=1024**3,
    lambda_config={"memory_mb": 3072, "timeout_seconds": 120, "ephemeral_storage_mb": 1024},
    strip_prefixes=("onnx/",),
)

#: ``vllm-async``: chat text generation with vLLM on a SageMaker async GPU
#: endpoint (``vllm-serving``). Instances and headroom must equal ``hub_vetting.VLLM_ASYNC``.
#: SageMaker async allows one hour per request; an answer is bounded well below that.
VLLM_ASYNC = HubProfile(
    profile_id="vllm-async",
    capability="text",
    driver="sagemaker-async",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="sagemaker-serving-v1",
    architecture="amd64",
    image_ref="extensions/images/vllm-serving/1.0.0",
    instance_type="ml.g5.2xlarge",
    instance_types=("ml.g5.2xlarge", "ml.g6e.xlarge"),
    billing="instance_hour",
    provision_base_seconds=900,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=900,
    scale_in_idle_minutes=10,
    headroom_ratio=0.20,
    headroom_min_bytes=2 * GB,
    # The vLLM DLC is built on CUDA 13. SageMaker's default host image for ml.g5 has driver 470
    # (CUDA 11.4) and cannot start it (CannotStartContainerError, test deployment, 2026-11-18); this AMI has
    # driver 580 (CUDA 13.0) and supports g5 and g6e.
    inference_ami_version="al2023-ami-sagemaker-inference-gpu-4-1",
)

#: ``sam-async``: Meta's Segment Anything (SAM 2 and SAM 3) image segmentation on a SageMaker
#: async GPU endpoint (``sam-serving``). Instances and headroom must equal
#: ``hub_vetting.SAM_ASYNC``. One image takes seconds; the timeout bounds a cold start's first
#: request too.
SAM_ASYNC = HubProfile(
    profile_id="sam-async",
    capability="segment",
    driver="sagemaker-async",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="sagemaker-serving-v1",
    architecture="amd64",
    image_ref="extensions/images/sam-serving/1.0.0",
    instance_type="ml.g5.xlarge",
    instance_types=("ml.g5.xlarge", "ml.g6.xlarge"),
    billing="instance_hour",
    provision_base_seconds=900,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=600,
    scale_in_idle_minutes=10,
    headroom_ratio=1.0,
    headroom_min_bytes=4 * GB,
)

PROFILES: Mapping[str, HubProfile] = {
    p.profile_id: p
    for p in (
        DIFFUSERS_ASYNC,
        TEI_ASYNC,
        ONNX_ASR_LAMBDA,
        ONNX_VISION_LAMBDA,
        VLLM_ASYNC,
        SAM_ASYNC,
    )
}

#: The most instances a ``sam-async`` request returns (``sam-serving``'s ``MAX_INSTANCES``).
SEGMENT_MAX_INSTANCES = 100

#: The engine's context and answer bounds for a ``vllm-async`` package. 16k tokens of KV cache
#: for a 7B model is about 1 GB, well inside the headroom; a longer context waits for a
#: measured larger instance.
TEXT_MAX_MODEL_LEN = 16_384
TEXT_MAX_OUTPUT_TOKENS = 4_096

#: The tensor names an ``onnx-vision`` graph uses (Hugging Face ONNX exports).
VISION_OUTPUTS = {
    "image-classification": ["logits"],
    "object-detection": ["logits", "pred_boxes"],
}

#: The TEI request and response a ``tei-async`` package's embedding contract names:
#: ``{"inputs": [...]}`` in, one float array per input out.
TEI_EMBEDDING = {"input_name": "inputs", "input_shape": [None], "output_name": "embeddings"}

_SLUG_CHARS = re.compile(r"[^a-z0-9]+")


def hub_model_id(repo: str, variant: str) -> str:
    """A stable package model_id for ``hf:<repo>#<variant>``: readable and collision-free.

    The readable part is lossy (``Org/Model_X`` and ``org/model-x`` share it), so a hash of the
    exact source key follows it.
    """
    slug = _SLUG_CHARS.sub("-", repo.lower()).strip("-")[:40].strip("-")
    digest = hashlib.sha256(f"hf:{repo}#{variant}".encode()).hexdigest()[:10]
    return f"{HUB_MODEL_PREFIX}{slug}-{digest}"


def _resolve_url(repo: str, revision: str, path: str) -> str:
    owner, name = repo.split("/")
    return (
        f"https://huggingface.co/{quote(owner, safe='')}/{quote(name, safe='')}"
        f"/resolve/{revision}/{quote(path)}"
    )


def generate_hub_package(
    *,
    repo: str,
    revision: str,
    variant: str,
    profile: str,
    vetting: Mapping[str, Any],
    instance_type: str | None = None,
) -> dict[str, Any]:
    """The ModelPackage manifest (a dict) for one vetted Hub repository at one commit.

    ``vetting`` is a passing preflight's stored result. It must be for this repo, commit and
    profile and list every selected file with a SHA-256; anything else is refused.
    ``instance_type`` replaces the fitted instance with another the weights fit, from the
    profile's candidates and larger instances (``INSTANCE_NOT_ALLOWED`` otherwise).
    """
    template = PROFILES.get(profile)
    if template is None:
        raise StateError(ErrorCode.PLACEMENT_INVALID, f"no Hub profile {profile!r}")
    if vetting.get("passed") is not True:
        raise StateError(ErrorCode.PREFLIGHT_NOT_PASSED, "the vetting result did not pass")
    for key, want in (("repo", repo), ("revision", revision), ("profile", profile)):
        if vetting.get(key) != want:
            raise StateError(
                ErrorCode.PREFLIGHT_MISMATCH,
                f"the vetting result is for {key} {vetting.get(key)!r}",
            )
    files = list(vetting.get("files") or [])
    if not files:
        raise StateError(ErrorCode.PREFLIGHT_MISMATCH, "the vetting result selects no files")
    weights = []
    for f in sorted(files, key=lambda f: f["file"]):
        if not re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256") or "")):
            raise StateError(ErrorCode.HASH_MISMATCH, f"{f.get('file')} has no SHA-256")
        weights.append(
            {
                "path": _logical(template, f["file"]),
                "upstream": {"type": "https", "url": _resolve_url(repo, revision, f["file"])},
                "member": "",
                "sha256": f["sha256"],
                "size": int(f["size"]),
            }
        )
    total = sum(w["size"] for w in weights)
    weight_bytes = int(vetting.get("weightBytes") or total)
    fitted = (vetting.get("fit") or {}).get("instanceType")
    if instance_type is not None and instance_type != fitted:
        allowed = template.instance_choices(weight_bytes)
        if instance_type not in allowed:
            raise StateError(
                ErrorCode.INSTANCE_NOT_ALLOWED,
                f"{instance_type} is not an instance {repo} fits; choose one of {allowed}",
            )
    chosen = instance_type or fitted
    name = repo.split("/", 1)[1]
    return {
        "api_version": "medialake.models/v1",
        "kind": "ModelPackage",
        "metadata": {
            "model_id": hub_model_id(repo, variant),
            "version": revision,
            "name": name if variant == "default" else f"{name} ({variant})",
            "description": f"{repo} at {revision[:12]}, imported from the Hugging Face Hub"[:200],
            "capability": template.capability,
            "license": vetting["license"],
            "source": {"type": "huggingface", "repo": repo, "revision": revision},
        },
        "spec": {
            "variants": [variant],
            "runtime": {
                "drivers": [
                    {
                        "driver": template.driver,
                        "driver_version": template.driver_version,
                        "image_contract": template.image_contract,
                        "architectures": [template.architecture],
                        "config": template.driver_config(weight_bytes, total, chosen),
                    }
                ]
            },
            "images": [
                {
                    "contract": template.image_contract,
                    "architecture": template.architecture,
                    "ref": template.image_ref,
                }
            ],
            "weights": weights,
            "billing": {"basis": template.billing},
            **({"limits": dict(template.limits)} if template.limits else {}),
            **_embedding(template, vetting),
            **_vision(template, vetting),
            **_text(template, vetting),
            **_segmentation(template, vetting),
        },
    }


def _vision(template: HubProfile, vetting: Mapping[str, Any]) -> dict[str, Any]:
    """A ``vision`` profile's contract: the task and label count vetting read."""
    if template.capability != "vision":
        return {}
    v = vetting.get("vision") or {}
    task, labels = v.get("task"), v.get("numLabels")
    if task not in VISION_OUTPUTS or not isinstance(labels, int) or labels <= 0:
        raise StateError(
            ErrorCode.PREFLIGHT_MISMATCH, "the vetting result names no vision task and labels"
        )
    return {
        "vision": {
            "task": task,
            "input_name": "pixel_values",
            "output_names": VISION_OUTPUTS[task],
            "num_labels": labels,
        }
    }


#: The prompts each Segment Anything family takes (``sam-serving``'s ``FAMILY_PROMPTS``).
SEGMENT_PROMPTS: Mapping[str, tuple[str, ...]] = {
    "sam2": ("box", "point", "auto"),
    "sam3": ("text", "box"),
}


def _segmentation(template: HubProfile, vetting: Mapping[str, Any]) -> dict[str, Any]:
    """A ``segment`` profile's contract: the family vetting read and the prompts it takes."""
    if template.capability != "segment":
        return {}
    family = (vetting.get("segmentation") or {}).get("family")
    if family not in SEGMENT_PROMPTS:
        raise StateError(
            ErrorCode.PREFLIGHT_MISMATCH, "the vetting result names no segmentation family"
        )
    return {
        "segmentation": {
            "task": "image-segmentation",
            "family": family,
            "prompts": list(SEGMENT_PROMPTS[family]),
            "max_instances": SEGMENT_MAX_INSTANCES,
        }
    }


def _text(template: HubProfile, vetting: Mapping[str, Any]) -> dict[str, Any]:
    """A ``text`` profile's chat contract, with the context length vetting read."""
    if template.capability != "text":
        return {}
    length = (vetting.get("text") or {}).get("contextLength")
    if not isinstance(length, int) or isinstance(length, bool) or length <= 0:
        raise StateError(ErrorCode.PREFLIGHT_MISMATCH, "the vetting result names no context length")
    max_model_len = min(length, TEXT_MAX_MODEL_LEN)
    if max_model_len <= TEXT_MAX_OUTPUT_TOKENS:
        raise StateError(
            ErrorCode.PREFLIGHT_MISMATCH,
            f"a context of {length} tokens leaves no room beside {TEXT_MAX_OUTPUT_TOKENS} "
            "output tokens",
        )
    return {
        "text": {
            "context_length": length,
            "max_model_len": max_model_len,
            "max_output_tokens": TEXT_MAX_OUTPUT_TOKENS,
        }
    }


def _logical(template: HubProfile, path: str) -> str:
    """The bundle path for a repository file: the profile's prefixes are dropped."""
    for prefix in template.strip_prefixes:
        if path.startswith(prefix):
            return path[len(prefix) :]
    return path


def _embedding(template: HubProfile, vetting: Mapping[str, Any]) -> dict[str, Any]:
    """An ``embed`` profile's contract, with the width vetting read from ``config.json``."""
    if template.capability != "embed":
        return {}
    dim = vetting.get("embeddingDim")
    if not isinstance(dim, int) or isinstance(dim, bool) or dim <= 0:
        raise StateError(
            ErrorCode.PREFLIGHT_MISMATCH, "the vetting result names no embedding width"
        )
    return {"embedding": {**TEI_EMBEDDING, "output_dim": dim}}


def manifest_digest(manifest: Mapping[str, Any]) -> str:
    """SHA-256 of a manifest in canonical JSON: two generations agree iff the digests do."""
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
