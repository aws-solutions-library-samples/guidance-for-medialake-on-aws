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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .errors import ErrorCode, StateError
from .hf_catalog import COMPANION_MOUNTS

__all__ = [
    "DIFFUSERS_ASYNC",
    "DIFFUSERS_VIDEO_ASYNC",
    "HUB_MODEL_PREFIX",
    "ONNX_ASR_LAMBDA",
    "ONNX_VISION_LAMBDA",
    "TEI_ASYNC",
    "SAM_ASYNC",
    "SEEDVR_ASYNC",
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
    #: GPUs of ``vram_bytes`` each; a model larger than one GPU is split across them.
    gpu_count: int = 1
    #: GPUs the instance has, when the image uses fewer (it serves on one of a p5.48xlarge's
    #: eight); 0: the same as ``gpu_count``. A container reports the instance's own count.
    host_gpus: int = 0


#: The instance classes a Hub profile may use (the first is still to be confirmed).
INSTANCES: Mapping[str, InstanceFacts] = {
    # 1 x L4 (24 GB), 8 vCPU, 32 GB RAM: offered in every region with SageMaker g6.
    "ml.g6.2xlarge": InstanceFacts(vram_bytes=24 * GB, local_storage_bytes=450 * GB),
    # 1 x L40S (48 GB); not offered for SageMaker endpoints in every region (eu-west-1 lacks it).
    "ml.g6e.xlarge": InstanceFacts(vram_bytes=48 * GB, local_storage_bytes=250 * GB),
    # 8 x H100 (80 GB each); the image serves on one. An admin-chosen fallback where the region
    # offers no g6e (eu-west-1): about 20 times the price, billed only while scaled up.
    # Also the multi-GPU choice for MiniMax-H3 (a 62 GB component per GPU), 2 TiB RAM.
    "ml.p5.48xlarge": InstanceFacts(
        vram_bytes=80 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=2_048 * GB,
        gpu_count=8,
    ),
    # 1 x A10G (24 GB), 128 GB RAM: serves a model larger than its GPU by offload, streaming the
    # transformer's blocks from host memory (FLUX.1-schnell: 13 to 19 s per 1024 x 1024 image).
    "ml.g5.8xlarge": InstanceFacts(
        vram_bytes=24 * GB, local_storage_bytes=900 * GB, host_memory_bytes=128 * GB
    ),
    # 8 x A100 (40 GB each), 1152 GB RAM, 8 x 1 TB NVMe: the primary for a model larger than one
    # GPU where the region offers no g6e (eu-west-1). The image splits the pipeline across GPUs.
    "ml.p4d.24xlarge": InstanceFacts(
        vram_bytes=40 * GB,
        local_storage_bytes=8_000 * GB,
        host_memory_bytes=1_152 * GB,
        gpu_count=8,
    ),
    # 4 x A10G (24 GB each), 192 GB RAM, 3.8 TB NVMe: the cheaper fallback to p4d.24xlarge.
    "ml.g5.12xlarge": InstanceFacts(
        vram_bytes=24 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=192 * GB,
        gpu_count=4,
    ),
    # 4 x L40S (48 GB each), 384 GB RAM, 3.8 TB NVMe: the multi-GPU choice where the region
    # offers g6e (us-east-1).
    "ml.g6e.12xlarge": InstanceFacts(
        vram_bytes=48 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=384 * GB,
        gpu_count=4,
    ),
    # 1 x H100 (80 GB), 256 GB RAM, 3.8 TB NVMe: a single GPU that holds a model past 48 GB.
    "ml.p5.4xlarge": InstanceFacts(vram_bytes=80 * GB, local_storage_bytes=3_800 * GB),
    # 4 x L4 (24 GB each), 192 GB RAM, 3.8 TB NVMe: a multi-GPU choice when g5.12xlarge has no
    # capacity.
    "ml.g6.12xlarge": InstanceFacts(
        vram_bytes=24 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=192 * GB,
        gpu_count=4,
    ),
    # 8 x A10G (24 GB each), 768 GB RAM, 7.6 TB NVMe.
    "ml.g5.48xlarge": InstanceFacts(
        vram_bytes=24 * GB,
        local_storage_bytes=7_600 * GB,
        host_memory_bytes=768 * GB,
        gpu_count=8,
    ),
    # 8 x L4 (24 GB each), 768 GB RAM, 7.6 TB NVMe.
    "ml.g6.48xlarge": InstanceFacts(
        vram_bytes=24 * GB,
        local_storage_bytes=7_600 * GB,
        host_memory_bytes=768 * GB,
        gpu_count=8,
    ),
    # 4 x L40S (48 GB each), 768 GB RAM, 3.8 TB NVMe.
    "ml.g6e.24xlarge": InstanceFacts(
        vram_bytes=48 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=768 * GB,
        gpu_count=4,
    ),
    # 8 x L40S (48 GB each), 1536 GB RAM, 7.6 TB NVMe.
    "ml.g6e.48xlarge": InstanceFacts(
        vram_bytes=48 * GB,
        local_storage_bytes=7_600 * GB,
        host_memory_bytes=1_536 * GB,
        gpu_count=8,
    ),
    # 4 x A10G (24 GB each), 384 GB RAM, 3.8 TB NVMe.
    "ml.g5.24xlarge": InstanceFacts(
        vram_bytes=24 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=384 * GB,
        gpu_count=4,
    ),
    # 4 x L4 (24 GB each), 384 GB RAM, 3.8 TB NVMe.
    "ml.g6.24xlarge": InstanceFacts(
        vram_bytes=24 * GB,
        local_storage_bytes=3_800 * GB,
        host_memory_bytes=384 * GB,
        gpu_count=4,
    ),
    # 1 x L40S (48 GB), 256 GB RAM, 900 GB NVMe: serves a larger model by offload.
    "ml.g6e.8xlarge": InstanceFacts(
        vram_bytes=48 * GB, local_storage_bytes=900 * GB, host_memory_bytes=256 * GB
    ),
    # 1 x L40S (48 GB), 512 GB RAM, 1.9 TB NVMe: serves a larger model by offload.
    "ml.g6e.16xlarge": InstanceFacts(
        vram_bytes=48 * GB, local_storage_bytes=1_900 * GB, host_memory_bytes=512 * GB
    ),
    # 1 x L40S (48 GB), 64 GB RAM, 450 GB NVMe: ``ml.g6e.xlarge``'s second pool for video.
    "ml.g6e.2xlarge": InstanceFacts(vram_bytes=48 * GB, local_storage_bytes=450 * GB),
    # 8 x A100 (80 GB each), 1152 GB RAM, 8 TB NVMe; the image serves on one GPU, like p5.48xlarge.
    "ml.p4de.24xlarge": InstanceFacts(
        vram_bytes=80 * GB,
        local_storage_bytes=8_000 * GB,
        host_memory_bytes=1_152 * GB,
        gpu_count=8,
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


#: Must equal ``hub_vetting.UNSPLITTABLE_MARKER`` and ``UNSPLITTABLE_COMPONENTS``.
UNSPLITTABLE_MARKER = "audio_scheduler/scheduler_config.json"
UNSPLITTABLE_COMPONENTS = ("transformer", "text_encoder")


def unsplittable_gpu_floor(files: Sequence[tuple[str, int]], headroom_min_bytes: int) -> int:
    """The memory one GPU needs for a modular pipeline (MiniMax-H3), or 0 for any other model.

    Such a pipeline loads the transformer and the text encoder whole onto one GPU: the larger of
    the two plus the video headroom must fit it. Equal to ``hub_vetting.unsplittable_gpu_floor``.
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
    #: Multi-GPU instances vetting picks (in this order) when no single GPU fits. Must equal
    #: ``hub_vetting.DIFFUSERS_ASYNC.multi_gpu_instances`` (a test pins the two).
    multi_gpu_instance_types: tuple[str, ...] = ()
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

    def instance_choices(self, weight_bytes: int, min_gpu: int = 0) -> list[str]:
        """Every instance that can serve the weights, the fitted one first.

        The GPU instances the weights plus headroom fit, then the offload instances whose host
        memory holds them (when the weights do not fit their GPU), cheapest first by listing.
        ``min_gpu`` (:func:`unsplittable_gpu_floor`) drops multi-GPU instances whose GPUs are
        smaller than the largest component of a model that cannot be split by layer.
        """
        if self.lambda_config is not None:
            return []
        need = weight_bytes + max(int(weight_bytes * self.headroom_ratio), self.headroom_min_bytes)
        names = [*(self.instance_types or (self.instance_type,)), *self.larger_instance_types]
        fits = [n for n in names if need <= INSTANCES[n].vram_bytes]
        offload = [
            n for n in self.offload_instance_types if self.serves_by_offload(n, weight_bytes)
        ]
        # Only a model that fits no single-GPU instance of the profile is split across GPUs.
        single = self.instance_types or (self.instance_type,)
        multi = (
            []
            if any(need <= INSTANCES[n].vram_bytes for n in single)
            else [
                n
                for n in self.multi_gpu_instance_types
                if INSTANCES[n].vram_bytes >= min_gpu and self.serves_multi_gpu(n, weight_bytes)
            ]
        )
        return list(dict.fromkeys([*fits[:1], *multi, *offload, *fits[1:]]))

    def serves_multi_gpu(self, instance: str, weight_bytes: int) -> bool:
        """A multi-GPU instance that holds the weights split across GPUs, or in host memory."""
        facts = INSTANCES[instance]
        need = weight_bytes + max(int(weight_bytes * self.headroom_ratio), self.headroom_min_bytes)
        return instance in self.multi_gpu_instance_types and (
            need <= facts.vram_bytes * facts.gpu_count
            or weight_bytes * OFFLOAD_HOST_RATIO <= facts.host_memory_bytes
        )

    def serves_by_offload(self, instance: str, weight_bytes: int) -> bool:
        facts = INSTANCES[instance]
        need = weight_bytes + max(int(weight_bytes * self.headroom_ratio), self.headroom_min_bytes)
        return (
            instance in self.offload_instance_types
            and need > facts.vram_bytes
            and weight_bytes * OFFLOAD_HOST_RATIO <= facts.host_memory_bytes
        )

    def driver_config(
        self,
        weight_bytes: int,
        total_bytes: int,
        instance_type: str | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """The driver config; ``instance_type`` is the one vetting fitted, else the default.

        A list is a SageMaker InstancePools fallback in priority order (first tried first).
        """
        if self.lambda_config is not None:
            return dict(self.lambda_config)
        if isinstance(instance_type, (list, tuple)):
            names = list(instance_type)
        else:
            names = [instance_type or self.instance_type]
        for name in names:
            if name not in INSTANCES:
                raise StateError(
                    ErrorCode.PLACEMENT_INVALID, f"{name} is not a {self.profile_id} instance"
                )
        need = math.ceil(total_bytes * self.storage_ratio)
        # One VolumeSizeInGB applies to every pool and SageMaker refuses it for an NVMe type, so
        # a pool is all NVMe (no volume) or all EBS (a volume); a mix cannot be built.
        ebs = [n for n in names if INSTANCES[n].local_storage_bytes == 0]
        if ebs and len(ebs) != len(names):
            raise StateError(
                ErrorCode.PLACEMENT_INVALID,
                f"{', '.join(ebs)} has no local NVMe and needs an EBS volume, which SageMaker "
                f"refuses for the NVMe types in {', '.join(names)}; install them separately",
            )
        volume: dict[str, int] = {}
        if ebs:
            volume = {"volume_size_gb": max(MIN_VOLUME_GB, math.ceil(need / GB))}
        for name in names:
            storage = INSTANCES[name].local_storage_bytes
            if storage and need > storage:
                raise StateError(
                    ErrorCode.PLACEMENT_INVALID,
                    f"{total_bytes / GB:.1f} GB of files needs {need / GB:.0f} GB of storage; "
                    f"{name} has {storage / GB:.0f} GB",
                )
        timeout = self.provision_base_seconds + self.provision_seconds_per_gb * math.ceil(
            weight_bytes / GB
        )
        # shortcut: the pool shares one bound, so scale one type's time by the pool count up to
        # SageMaker's 3600 s maximum; raise it if a model's own download exceeds that.
        timeout = min(timeout, 7200) if len(names) == 1 else min(timeout * len(names), 3600)
        return {
            "instance_types": names,
            "provision_timeout_seconds": timeout,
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
    larger_instance_types=("ml.p5.4xlarge", "ml.p5.48xlarge", "ml.p4de.24xlarge"),
    offload_instance_types=("ml.g5.8xlarge", "ml.g6e.8xlarge", "ml.g6e.16xlarge"),
    multi_gpu_instance_types=(
        "ml.p4d.24xlarge",
        "ml.g5.12xlarge",
        "ml.g6e.12xlarge",
        "ml.g6.12xlarge",
        "ml.g5.48xlarge",
        "ml.g6.48xlarge",
        "ml.g6e.24xlarge",
        "ml.g6e.48xlarge",
        "ml.g5.24xlarge",
        "ml.g6.24xlarge",
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
    ),
    billing="instance_hour",
    provision_base_seconds=900,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=900,
    scale_in_idle_minutes=10,
)

#: ``diffusers-video-async``: text-to-video and image-to-video on the same ``hf-diffusers-serving``
#: image as ``diffusers-async``. Instances, multi-GPU order and headroom must equal
#: ``hub_vetting.DIFFUSERS_VIDEO_ASYNC`` (a test pins them). A clip is minutes of GPU time, so the
#: invocation timeout is SageMaker's async maximum (one hour); the container also caps frames,
#: pixels and steps so no request is meant to reach it.
DIFFUSERS_VIDEO_ASYNC = HubProfile(
    profile_id="diffusers-video-async",
    capability="video",
    driver="sagemaker-async",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="sagemaker-serving-v1",
    architecture="amd64",
    image_ref="extensions/images/hf-diffusers-serving/1.0.0",
    instance_type="ml.g6e.xlarge",
    instance_types=("ml.g6e.xlarge", "ml.g6e.2xlarge"),
    larger_instance_types=("ml.p5.4xlarge", "ml.p5.48xlarge", "ml.p4de.24xlarge"),
    multi_gpu_instance_types=(
        "ml.g6e.12xlarge",
        "ml.p4d.24xlarge",
        "ml.g6e.24xlarge",
        "ml.g6e.48xlarge",
        "ml.g5.12xlarge",
        "ml.g6.12xlarge",
        "ml.g5.24xlarge",
        "ml.g6.24xlarge",
        "ml.g5.48xlarge",
        "ml.g6.48xlarge",
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
    ),
    billing="instance_hour",
    provision_base_seconds=900,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=3600,
    scale_in_idle_minutes=10,
    headroom_ratio=0.30,
    headroom_min_bytes=8 * GB,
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

#: ``seedvr-async``: SeedVR2 3B and 7B video and image super-resolution on a SageMaker async GPU endpoint
#: (``seedvr-serving``). Instances and headroom must equal ``hub_vetting.SEEDVR_ASYNC``. A clip is
#: minutes of GPU time, so the invocation timeout is SageMaker's async maximum (one hour); the
#: container also caps frames and pixels so no request is meant to reach it. ``larger`` are admin
#: choices when g6e capacity is short (p4de has proven capacity; the image serves on one GPU).
SEEDVR_ASYNC = HubProfile(
    profile_id="seedvr-async",
    capability="upscale",
    driver="sagemaker-async",
    driver_version=">=1.0.0 <2.0.0",
    image_contract="sagemaker-serving-v1",
    architecture="amd64",
    image_ref="extensions/images/seedvr-serving/1.0.0",
    instance_type="ml.g6e.xlarge",
    # More 48 GB single-GPU sizes so a pool can fall back when g6e.xlarge/2xlarge have no capacity.
    instance_types=("ml.g6e.xlarge", "ml.g6e.2xlarge", "ml.g6e.8xlarge", "ml.g6e.16xlarge"),
    larger_instance_types=("ml.p5.4xlarge", "ml.p4de.24xlarge"),
    billing="instance_hour",
    provision_base_seconds=900,
    provision_seconds_per_gb=30,
    invocation_timeout_seconds=3600,
    scale_in_idle_minutes=10,
    headroom_ratio=0.0,
    headroom_min_bytes=20 * GB,
)

PROFILES: Mapping[str, HubProfile] = {
    p.profile_id: p
    for p in (
        DIFFUSERS_ASYNC,
        DIFFUSERS_VIDEO_ASYNC,
        TEI_ASYNC,
        ONNX_ASR_LAMBDA,
        ONNX_VISION_LAMBDA,
        VLLM_ASYNC,
        SAM_ASYNC,
        SEEDVR_ASYNC,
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
    instance_types: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The ModelPackage manifest (a dict) for one vetted Hub repository at one commit.

    ``vetting`` is a passing preflight's stored result. It must be for this repo, commit and
    profile and list every selected file with a SHA-256; anything else is refused.
    ``instance_type`` replaces the fitted instance with another the weights fit, from the
    profile's candidates and larger instances (``INSTANCE_NOT_ALLOWED`` otherwise).
    ``instance_types`` is a priority-ordered list of them (a SageMaker InstancePools fallback),
    exclusive with ``instance_type``.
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
    companions = list(vetting.get("companions") or [])
    mounts = [str(c.get("mount")) for c in companions]
    if len(set(mounts)) != len(mounts) or any(m not in COMPANION_MOUNTS for m in mounts):
        raise StateError(
            ErrorCode.PREFLIGHT_MISMATCH, f"the vetting result's companions {mounts} are not valid"
        )
    for c in companions:
        # A companion's files are staged under its mount folder, from its own repository.
        crepo, crev = str(c.get("repo")), str(c.get("revision"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", crepo):
            raise StateError(ErrorCode.PREFLIGHT_MISMATCH, f"companion {crepo!r} is invalid")
        for f in sorted(c.get("files") or [], key=lambda f: f["file"]):
            if not re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256") or "")):
                raise StateError(ErrorCode.HASH_MISMATCH, f"{crepo} {f.get('file')} has no SHA-256")
            weights.append(
                {
                    "path": f"{c['mount']}/{f['file']}",
                    "upstream": {"type": "https", "url": _resolve_url(crepo, crev, f["file"])},
                    "member": "",
                    "sha256": f["sha256"],
                    "size": int(f["size"]),
                }
            )
    paths = [w["path"] for w in weights]
    if len(set(paths)) != len(paths):
        raise StateError(ErrorCode.PREFLIGHT_MISMATCH, "two files stage to the same path")
    total = sum(w["size"] for w in weights)
    weight_bytes = int(vetting.get("weightBytes") or total)
    fitted = (vetting.get("fit") or {}).get("instanceType")
    if instance_type is not None and instance_types:
        raise StateError(ErrorCode.INSTANCE_NOT_ALLOWED, "name instance_type or instance_types")
    wanted = [instance_type] if instance_type is not None else list(instance_types or [])
    if len(set(wanted)) != len(wanted):
        raise StateError(ErrorCode.INSTANCE_NOT_ALLOWED, f"{wanted} repeats an instance type")
    allowed = template.instance_choices(
        weight_bytes,
        unsplittable_gpu_floor(
            [(f["file"], int(f["size"])) for f in files], template.headroom_min_bytes
        ),
    )
    for t in wanted:
        if t != fitted and t not in allowed:
            raise StateError(
                ErrorCode.INSTANCE_NOT_ALLOWED,
                f"{t} is not an instance {repo} fits; choose one of {allowed}",
            )
    chosen = wanted if len(wanted) > 1 else (wanted[0] if wanted else fitted)
    name = repo.split("/", 1)[1]
    return {
        "api_version": "medialake.models/v1",
        "kind": "ModelPackage",
        "metadata": {
            "model_id": hub_model_id(repo, variant),
            "version": revision,
            "name": name if variant == "default" else f"{name} ({variant})",
            "description": (
                f"{repo} at {revision[:12]}"
                + "".join(f" with {c['repo']} at {str(c['revision'])[:12]}" for c in companions)
                + ", imported from the Hugging Face Hub"
            )[:200],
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
            **_upscale(template, vetting),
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


#: What a ``seedvr-async`` package declares (``seedvr-serving``'s limits and the worker's
#: ``seedvr-async.ts`` pin the same numbers).
UPSCALE_TASKS = ("video-upscale", "image-upscale")
UPSCALE_MAX_FRAMES = 240
UPSCALE_MAX_SCALE = 4


def _upscale(template: HubProfile, vetting: Mapping[str, Any]) -> dict[str, Any]:
    """An ``upscale`` profile's contract: the family vetting fixed and the image's limits."""
    if template.capability != "upscale":
        return {}
    family = (vetting.get("upscale") or {}).get("family")
    if family != "seedvr2":
        raise StateError(ErrorCode.PREFLIGHT_MISMATCH, "the vetting result names no upscale family")
    return {
        "upscale": {
            "family": family,
            "tasks": list(UPSCALE_TASKS),
            "max_frames": UPSCALE_MAX_FRAMES,
            "max_scale": UPSCALE_MAX_SCALE,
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
