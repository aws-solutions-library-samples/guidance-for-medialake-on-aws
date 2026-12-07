"""A node's typed ``compute`` block and what it resolves to.

A node manifest declares its sizing in the words of the compute it runs on::

    {"type": "lambda", "profile": "HEAVY", "timeout_seconds": 900}
    {"type": "fargate", "vcpu": 4, "memory_mb": 8192, "ephemeral_gb": 200, "timeout_seconds": 21600}
    {"type": "batch", "vcpu": 5, "memory_mb": 10240, "gpu": {"count": 1}, "timeout_seconds": 21600}
    {"type": "agentcore", "timeout_seconds": 300}

``resolve_compute`` turns that block (and, later, a step's own override) into the sizing
the deploy provisions and the node catalog serves, so one table answers both. The Lambda
table and its clamp are the deploy worker's, moved here unchanged in value; the Fargate
tier table is the provisioner's.

Which type a node declares follows its ``execution_pattern`` (``COMPUTE_TYPE_FOR_PATTERN``).
``task_token`` and ``human_approval`` nodes run a Lambda of their own (the submit or
callback handler), so they declare ``lambda``; ``eventbridge`` nodes (triggers) run no
node code and declare none.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

__all__ = [
    "COMPUTE_TYPE_FOR_PATTERN",
    "DEFAULT_PROFILE",
    "FARGATE_CPU_TIERS",
    "LAMBDA_EPHEMERAL_RANGE",
    "LAMBDA_MEMORY_RANGE",
    "LAMBDA_TIMEOUT_RANGE",
    "PROFILE_SIZING",
    "STEP_COMPUTE_PROFILES",
    "AgentcoreCompute",
    "AgentcoreSizing",
    "BatchCompute",
    "BatchGpu",
    "BatchSizing",
    "FargateCompute",
    "FargateSizing",
    "LambdaCompute",
    "LambdaSizing",
    "NodeCompute",
    "ResolvedCompute",
    "batch_shape",
    "compute_type_for_pattern",
    "describe_compute",
    "fargate_pair",
    "parse_compute",
    "resolve_compute",
]

# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

#: Node Lambda sizing per profile: (memory MB, timeout s, ephemeral /tmp MB). The
#: deploy worker's table, moved here so the catalog read and the deploy share it.
#: HEAVY gets the 10,240 MB /tmp ceiling because HEAVY nodes stage large media there;
#: API_PARALLEL is one full vCPU (1,769 MB) with the API timeout; API is 512 MB to
#: match the platform construct. See the deploy worker's history for each value.
PROFILE_SIZING: dict[str, tuple[int, int, int]] = {
    "API": (512, 35, 512),
    "API_PARALLEL": (1769, 35, 512),
    "BACKGROUND": (1024, 300, 512),
    "HEAVY": (4096, 900, 10240),
    "LIGHT": (512, 120, 512),
    "VCPU_1": (1769, 300, 512),
    "VCPU_2": (3538, 600, 2048),
    "VCPU_4": (7076, 900, 4096),
    "VCPU_6": (10240, 900, 10240),
}

DEFAULT_PROFILE = "BACKGROUND"

#: The rungs a step may choose for a Lambda node.
STEP_COMPUTE_PROFILES: tuple[str, ...] = ("LIGHT", "VCPU_1", "VCPU_2", "VCPU_4", "VCPU_6")

#: Lambda's own hard limits on CreateFunction / UpdateFunctionConfiguration.
LAMBDA_MEMORY_RANGE = (128, 10240)
LAMBDA_TIMEOUT_RANGE = (1, 900)
LAMBDA_EPHEMERAL_RANGE = (512, 10240)

#: Fargate task sizes: (cpu units, min memory MiB, max memory MiB). Memory steps by
#: 1,024 MiB within a band.
FARGATE_CPU_TIERS: tuple[tuple[int, int, int], ...] = (
    (512, 1024, 4096),
    (1024, 2048, 8192),
    (2048, 4096, 16384),
    (4096, 8192, 30720),
    (8192, 16384, 61440),
    (16384, 32768, 122880),
)

#: Batch (EC2 GPU) floors: a GPU instance is never smaller than this.
BATCH_MIN_VCPUS = 2
BATCH_MIN_MEMORY_MIB = 2048

ComputeType = Literal["lambda", "fargate", "batch", "agentcore"]

#: The compute type a node of each execution pattern declares; ``None``: no block.
COMPUTE_TYPE_FOR_PATTERN: dict[str, ComputeType | None] = {
    "lambda": "lambda",
    "task_token": "lambda",
    "human_approval": "lambda",
    "ecs_fargate": "fargate",
    "aws_batch": "batch",
    "agentcore": "agentcore",
    "eventbridge": None,
}


def compute_type_for_pattern(execution_pattern: str) -> ComputeType | None:
    """The compute type a node of this pattern declares (``None``: it declares none)."""
    return COMPUTE_TYPE_FOR_PATTERN.get(str(execution_pattern), "lambda")


# ---------------------------------------------------------------------------
# Manifest models
# ---------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LambdaCompute(_Strict):
    """A Lambda function. ``profile`` is the baseline; the other keys override it."""

    type: Literal["lambda"] = "lambda"
    profile: (
        Literal[
            "API",
            "API_PARALLEL",
            "BACKGROUND",
            "HEAVY",
            "LIGHT",
            "VCPU_1",
            "VCPU_2",
            "VCPU_4",
            "VCPU_6",
        ]
        | None
    ) = None
    memory_mb: int | None = Field(default=None, ge=128, le=10240)
    ephemeral_mb: int | None = Field(default=None, ge=512, le=10240)
    #: The task's deadline; absent, the profile's. A Lambda is clamped to 900 s; a
    #: longer value is the Step Functions deadline of a task-token step whose handler
    #: returns at once.
    timeout_seconds: int | None = Field(default=None, ge=1)


class FargateCompute(_Strict):
    """An ECS Fargate task of this size."""

    type: Literal["fargate"]
    vcpu: float = Field(ge=0.25, le=16)
    memory_mb: int = Field(ge=512, le=122880)
    ephemeral_gb: int | None = Field(default=None, ge=21, le=200)
    timeout_seconds: int = Field(default=3600, ge=1)

    @model_validator(mode="after")
    def _valid_pair(self) -> FargateCompute:
        cpu = round(self.vcpu * 1024)
        for units, low, high in FARGATE_CPU_TIERS:
            if units == cpu:
                if not low <= self.memory_mb <= high or self.memory_mb % 1024:
                    raise ValueError(
                        f"fargate memory_mb {self.memory_mb} is not valid with vcpu "
                        f"{self.vcpu}: use a multiple of 1024 from {low} to {high}"
                    )
                return self
        valid = ", ".join(str(u / 1024).rstrip("0").rstrip(".") for u, _, _ in FARGATE_CPU_TIERS)
        raise ValueError(f"fargate vcpu {self.vcpu} is not a Fargate size; use one of {valid}")


class BatchGpu(_Strict):
    count: int = Field(default=1, ge=1, le=8)
    #: The GPU family the job needs, when it matters (informational today).
    kind: str | None = None


class BatchCompute(_Strict):
    """An AWS Batch job on a GPU instance."""

    type: Literal["batch"]
    vcpu: int = Field(ge=BATCH_MIN_VCPUS, le=192)
    memory_mb: int = Field(ge=BATCH_MIN_MEMORY_MIB)
    gpu: BatchGpu = Field(default_factory=BatchGpu)
    timeout_seconds: int = Field(default=3600, ge=1)


class AgentcoreCompute(_Strict):
    """An AgentCore invocation; its runtime is sized by AgentCore."""

    type: Literal["agentcore"]
    timeout_seconds: int = Field(default=300, ge=1)


NodeCompute = Annotated[
    Union[LambdaCompute, FargateCompute, BatchCompute, AgentcoreCompute],  # noqa: UP007
    Field(discriminator="type"),
]

_ADAPTER: TypeAdapter[Any] = TypeAdapter(NodeCompute)


def parse_compute(raw: Any) -> LambdaCompute | FargateCompute | BatchCompute | AgentcoreCompute:
    """Validate a ``compute`` block (a dict, or one of the models)."""
    if isinstance(raw, (LambdaCompute, FargateCompute, BatchCompute, AgentcoreCompute)):
        return raw
    if isinstance(raw, Mapping):
        raw = {k: (int(v) if _is_whole_decimal(v) else v) for k, v in raw.items()}
    return _ADAPTER.validate_python(raw)


def _is_whole_decimal(value: Any) -> bool:
    from decimal import Decimal

    return isinstance(value, Decimal) and value == value.to_integral_value()


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LambdaSizing:
    memory_mb: int
    timeout_seconds: int
    ephemeral_mb: int
    profile: str
    type: Literal["lambda"] = "lambda"


@dataclass(frozen=True)
class FargateSizing:
    cpu_units: int
    memory_mb: int
    ephemeral_gb: int | None
    timeout_seconds: int
    type: Literal["fargate"] = "fargate"

    @property
    def vcpu(self) -> float:
        return self.cpu_units / 1024


@dataclass(frozen=True)
class BatchSizing:
    vcpu: int
    memory_mb: int
    gpu_count: int
    gpu_kind: str | None
    timeout_seconds: int
    type: Literal["batch"] = "batch"


@dataclass(frozen=True)
class AgentcoreSizing:
    timeout_seconds: int
    type: Literal["agentcore"] = "agentcore"


ResolvedCompute = Union[LambdaSizing, FargateSizing, BatchSizing, AgentcoreSizing]  # noqa: UP007


def _clamp(value: int, bounds: tuple[int, int]) -> int:
    return max(bounds[0], min(bounds[1], value))


def _lambda(node: LambdaCompute, step: Mapping[str, Any] | None) -> LambdaSizing:
    step_profile = (step or {}).get("profile")
    profile = str(step_profile or node.profile or DEFAULT_PROFILE).upper()
    memory, timeout, ephemeral = PROFILE_SIZING.get(profile, PROFILE_SIZING[DEFAULT_PROFILE])
    if profile not in PROFILE_SIZING:
        profile = DEFAULT_PROFILE
    # A step profile replaces the node's whole baseline, its memory and /tmp
    # overrides included: those belong to the node's own profile.
    if not step_profile:
        if node.memory_mb:
            memory = node.memory_mb
        if node.ephemeral_mb:
            ephemeral = node.ephemeral_mb
    step_timeout = (step or {}).get("timeout_seconds") or (step or {}).get("timeoutSeconds")
    timeout = int(step_timeout or node.timeout_seconds or timeout)
    return LambdaSizing(
        memory_mb=_clamp(int(memory), LAMBDA_MEMORY_RANGE),
        timeout_seconds=_clamp(timeout, LAMBDA_TIMEOUT_RANGE),
        ephemeral_mb=_clamp(int(ephemeral), LAMBDA_EPHEMERAL_RANGE),
        profile=profile,
    )


def resolve_compute(
    node_compute: Any,
    step_compute: Mapping[str, Any] | None = None,
) -> ResolvedCompute:
    """What a node's ``compute`` block (and a step's override) provisions.

    ``node_compute`` is a stored or manifest block; ``None`` reads as a Lambda on the
    default profile. For ``fargate`` and ``batch`` a step override replaces the keys it
    sets and the rest come from the node.
    """
    node = parse_compute(node_compute) if node_compute else LambdaCompute()
    if isinstance(node, LambdaCompute):
        return _lambda(node, step_compute)
    overrides = {k: v for k, v in (step_compute or {}).items() if v is not None and k != "type"}
    if overrides:
        base = node.model_dump()
        # A step's `gpu: {count}` keeps the node's GPU kind.
        if isinstance(overrides.get("gpu"), Mapping) and isinstance(base.get("gpu"), Mapping):
            overrides["gpu"] = {**base["gpu"], **overrides["gpu"]}
        node = parse_compute({**base, **overrides})
    if isinstance(node, FargateCompute):
        return FargateSizing(
            cpu_units=round(node.vcpu * 1024),
            memory_mb=node.memory_mb,
            ephemeral_gb=node.ephemeral_gb,
            timeout_seconds=node.timeout_seconds,
        )
    if isinstance(node, BatchCompute):
        return BatchSizing(
            vcpu=node.vcpu,
            memory_mb=node.memory_mb,
            gpu_count=node.gpu.count,
            gpu_kind=node.gpu.kind,
            timeout_seconds=node.timeout_seconds,
        )
    return AgentcoreSizing(timeout_seconds=node.timeout_seconds)


def _sizing_dict(sizing: ResolvedCompute) -> dict[str, Any]:
    if isinstance(sizing, LambdaSizing):
        return {
            "profile": sizing.profile,
            "memory_mb": sizing.memory_mb,
            "timeout_seconds": sizing.timeout_seconds,
            "ephemeral_mb": sizing.ephemeral_mb,
        }
    if isinstance(sizing, FargateSizing):
        return {
            "vcpu": sizing.vcpu,
            "memory_mb": sizing.memory_mb,
            "ephemeral_gb": sizing.ephemeral_gb,
            "timeout_seconds": sizing.timeout_seconds,
        }
    if isinstance(sizing, BatchSizing):
        return {
            "vcpu": sizing.vcpu,
            "memory_mb": sizing.memory_mb,
            "gpu_count": sizing.gpu_count,
            "gpu_kind": sizing.gpu_kind,
            "timeout_seconds": sizing.timeout_seconds,
        }
    return {"timeout_seconds": sizing.timeout_seconds}


def describe_compute(node_compute: Any) -> dict[str, Any] | None:
    """What the node catalog serves as ``compute``.

    ``{type, default, options}``: ``default`` is the node's own resolved sizing;
    ``options`` what a step may choose for that type (the step rungs for ``lambda``,
    the vCPU tiers with their memory range for ``fargate``; none yet for ``batch`` and
    ``agentcore``). ``None`` for a node that declares no block.
    """
    if not node_compute:
        return None
    node = parse_compute(node_compute)
    options: list[dict[str, Any]] = []
    if isinstance(node, LambdaCompute):
        for rung in STEP_COMPUTE_PROFILES:
            options.append(_sizing_dict(_lambda(node, {"profile": rung})))
    elif isinstance(node, FargateCompute):
        options = [
            {"vcpu": units / 1024, "min_memory_mb": low, "max_memory_mb": high}
            for units, low, high in FARGATE_CPU_TIERS
        ]
    return {"type": node.type, "default": _sizing_dict(resolve_compute(node)), "options": options}


# ---------------------------------------------------------------------------
# The provisioner's older rules, kept for the one-time rewrite and its proof
# ---------------------------------------------------------------------------


def fargate_pair(memory_mb: int | None) -> tuple[int, int]:
    """``(cpu_units, memory_mb)`` the provisioner snapped a Lambda-terms memory to.

    The rule nodes were provisioned by before ``compute``: the first tier giving at
    least the CPU the memory implies at ~1 vCPU per 1,769 MB, memory clamped into its
    band and rounded up to a whole GiB.
    """
    requested = max(512, int(memory_mb or 1024))
    implied = int(requested * 1024 / 1769)
    for cpu, low, high in FARGATE_CPU_TIERS:
        if cpu >= implied and requested <= high:
            memory = max(low, requested)
            memory = ((memory + 1023) // 1024) * 1024
            return cpu, min(memory, high)
    cpu, _low, high = FARGATE_CPU_TIERS[-1]
    return cpu, high


def batch_shape(memory_mb: int | None) -> tuple[int, int]:
    """``(vcpu, memory_mb)`` the provisioner derived from a Lambda-terms memory."""
    memory = max(BATCH_MIN_MEMORY_MIB, int(memory_mb or BATCH_MIN_MEMORY_MIB))
    vcpus = max(BATCH_MIN_VCPUS, int(memory * 1024 / 1769 / 1024) or 0)
    return vcpus, memory
