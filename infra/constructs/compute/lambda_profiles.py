"""Lambda resource profiles for Media Lake.

This module provides predefined resource profiles for Lambda functions
with memory, timeout, and CPU allocation optimized for different workloads.

AWS Lambda CPU Allocation:
- 128 MB = ~0.07 vCPU
- 1,769 MB = 1 vCPU (full core)
- 3,538 MB = 2 vCPUs
- 10,240 MB = 6 vCPUs
"""

from dataclasses import dataclass
from enum import StrEnum

from aws_cdk import Duration


class LambdaProfileType(StrEnum):
    """Lambda profile type identifiers."""

    API = "api"
    API_PARALLEL = "api_parallel"
    BACKGROUND = "background"
    HEAVY = "heavy"
    LONG_IO = "long_io"
    LIGHT = "light"
    VCPU_1 = "vcpu_1"
    VCPU_2 = "vcpu_2"
    VCPU_4 = "vcpu_4"
    VCPU_6 = "vcpu_6"


@dataclass(frozen=True)
class LambdaProfile:
    """Lambda resource profile configuration.

    Attributes:
        name: Profile identifier
        memory_size_mb: Memory allocation in MB
        timeout: Function timeout duration
        description: Human-readable profile description
        vcpus: Approximate vCPU allocation
        reserved_concurrent_executions: Optional concurrency limit
    """

    name: str
    memory_size_mb: int
    timeout: Duration
    description: str
    vcpus: float
    reserved_concurrent_executions: int | None = None

    @property
    def memory_size(self) -> int:
        """Get memory size for CDK."""
        return self.memory_size_mb


class LambdaProfiles:
    """Predefined Lambda resource profiles for Media Lake.

    Profiles:
        API: Standard API handlers (512 MB, 35s, ~0.29 vCPU)
        API_PARALLEL: Multi-threaded API handlers (1769 MB, 35s, 1 vCPU)
        BACKGROUND: Queue/event processors (1024 MB, 5min, ~0.58 vCPU)
        HEAVY: Compute-intensive processing (4096 MB, 15min, ~2.3 vCPUs)
        LONG_IO: Slow synchronous provider calls (1024 MB, 15min, ~0.58 vCPU)

    The vCPU ladder, for Step Functions nodes and queue/event workers. API and
    API_PARALLEL are NOT appropriate for either: their 35s timeout is API
    Gateway's 29s limit plus buffer, which no node or worker is subject to.

        LIGHT: Trivial glue (512 MB, 2min, ~0.29 vCPU)
        VCPU_1: One full vCPU, background timeout (1769 MB, 5min, 1 vCPU)
        VCPU_2: Real parallelism starts here (3538 MB, 10min, 2 vCPUs)
        VCPU_4: Parallel decode/encode (7076 MB, 15min, 4 vCPUs)
        VCPU_6: Lambda's ceiling (10240 MB, 15min, ~5.79 vCPUs)

    Usage:
        from .lambda_profiles import LambdaProfiles

        fn = BaseLambda(
            self, "MyFunction",
            props=BaseLambdaProps(
                entry="backend/src/my-function",
                profile=LambdaProfiles.API,
            )
        )
    """

    # Standard API handlers — 512 MB gives ~0.29 vCPU which significantly
    # reduces cold-start init time compared to 256 MB while keeping cost low.
    API = LambdaProfile(
        name="api",
        memory_size_mb=512,
        timeout=Duration.seconds(35),
        description="Standard API handlers - fast cold starts with 512 MB",
        vcpus=0.29,
    )

    # Multi-threaded API handlers - 1 full vCPU for parallel processing
    # Use for CPU-bound operations that benefit from multi-threading
    API_PARALLEL = LambdaProfile(
        name="api_parallel",
        memory_size_mb=1769,
        timeout=Duration.seconds(35),
        description="Multi-threaded API handlers - 1 full vCPU",
        vcpus=1.0,
    )

    # Lambda's memory ceiling at an API timeout.
    #
    # Deliberately NOT `VCPU_6`: that profile carries a 15-minute timeout, which on a
    # handler API Gateway abandons at 29 s is a promise nothing can keep — the caller
    # is long gone while the function keeps billing. This pairs the same ~5.79 vCPUs
    # with the API envelope.
    #
    # For a request that fans out across several indexes, embeds a query and fuses the
    # results, memory is bought for CPU rather than for footprint: Lambda allocates
    # CPU strictly in proportion to memory, so a handler doing concurrent work at
    # 512 MB (~0.29 vCPU) interleaves it on a third of a core no matter how wide the
    # fan-out is.
    API_MAX = LambdaProfile(
        name="api_max",
        memory_size_mb=10240,
        timeout=Duration.seconds(35),
        description="Lambda's memory ceiling (~5.79 vCPU) at the API Gateway timeout",
        vcpus=5.79,
    )

    # Background processors - SQS, EventBridge, S3 triggers
    BACKGROUND = LambdaProfile(
        name="background",
        memory_size_mb=1024,
        timeout=Duration.minutes(5),
        description="Background processors - queue and event handlers",
        vcpus=0.58,
    )

    # Heavy compute - image/video processing, ML inference
    HEAVY = LambdaProfile(
        name="heavy",
        memory_size_mb=4096,
        timeout=Duration.minutes(15),
        description="Heavy compute - image/video processing, ML inference",
        vcpus=2.3,
    )

    # Long I/O waits - a slow synchronous provider call, not compute.
    #
    # Deliberately NOT HEAVY. Both run for 15 minutes, but this work is a Lambda
    # sitting idle on one HTTPS request to a model provider: it needs the wall
    # clock, not the cores. HEAVY's 4096 MB would bill four times the memory for a
    # quarter of an hour to do nothing with it, since Lambda charges
    # memory x duration.
    #
    # 15 minutes is the ceiling because it is Lambda's, and it is enough: this
    # profile exists for models that ARE synchronous but overrun API Gateway's
    # 29-second limit. A provider with no synchronous entry point at all
    # (TwelveLabs Marengo embed) cannot be served by holding an invocation open
    # for any duration and uses the re-drive/poll path instead.
    LONG_IO = LambdaProfile(
        name="long_io",
        memory_size_mb=1024,
        timeout=Duration.minutes(15),
        description="Long I/O waits - slow synchronous provider calls",
        vcpus=0.58,
    )

    # ------------------------------------------------------------------
    # The vCPU ladder — for Step Functions nodes and queue/event workers
    # ------------------------------------------------------------------
    #
    # Lambda allocates CPU strictly in proportion to memory: 1,769 MB is exactly
    # one vCPU and it scales linearly either side. So memory is the only dial and
    # these rungs name what you actually get, because "1024 MB" does not tell a
    # node author that they are on 0.58 of a core and their threads are
    # time-slicing against each other.
    #
    # Why this ladder exists: neither API nor API_PARALLEL is appropriate for a
    # node or a worker. Both carry a 35 s timeout, and that number is not a
    # workload judgement — it is API Gateway's 29 s integration limit plus
    # buffer. A node is invoked by Step Functions and a worker by SQS or
    # EventBridge; neither has that ceiling. Before this ladder the only way to
    # get a full vCPU was API_PARALLEL, so asking for CPU meant also accepting an
    # API-shaped timeout, and the only alternative was HEAVY at 4 GB.
    #
    # That mattered concretely. `frame-extract-plan`, `shot-plan` and `face-plan`
    # sat on API at 0.15 vCPU (256 MB, before that drift was fixed) and spent
    # ~8 s per fresh container on boto3 client construction, credential
    # resolution and TLS handshakes — 5.3 s before the handler emitted anything
    # and 4.0 s after it finished, against a 200 ms init. Three such states in one
    # execution was ~24 s of a 69.5 s run.
    #
    # Above 1,769 MB the extra allocation buys real threads, so PARALLELISM
    # starts at VCPU_2 — below one core, concurrent work interleaves rather than
    # running at once.

    # Trivial glue: one outbound call, no media decode, no fan-out. The
    # non-API-shaped replacement for nodes that were on API purely because it was
    # the smallest profile — 120 s rather than 35 s because nothing here is bound
    # by an API Gateway deadline.
    LIGHT = LambdaProfile(
        name="light",
        memory_size_mb=512,
        timeout=Duration.seconds(120),
        description="Trivial glue - one call, no decode (~0.29 vCPU)",
        vcpus=0.29,
    )

    # One FULL vCPU with a background timeout — the rung that did not exist.
    # For work that is latency-bound on other services (many concurrent outbound
    # calls from one invocation) or single-threaded CPU work that should not be
    # time-sliced.
    VCPU_1 = LambdaProfile(
        name="vcpu_1",
        memory_size_mb=1769,
        timeout=Duration.minutes(5),
        description="One full vCPU, background timeout - no time-slicing",
        vcpus=1.0,
    )

    # Two vCPUs: the first rung where threads genuinely run in parallel.
    VCPU_2 = LambdaProfile(
        name="vcpu_2",
        memory_size_mb=3538,
        timeout=Duration.minutes(10),
        description="Two vCPUs - first rung with real parallelism",
        vcpus=2.0,
    )

    # Four vCPUs for parallel decode/encode and batched inference.
    VCPU_4 = LambdaProfile(
        name="vcpu_4",
        memory_size_mb=7076,
        timeout=Duration.minutes(15),
        description="Four vCPUs - parallel decode/encode, batched inference",
        vcpus=4.0,
    )

    # Lambda's ceiling. 10,240 MB is ~5.79 vCPU, not 6 — the memory maximum is
    # not a whole multiple of 1,769, so this rung is deliberately named for the
    # ~6 cores it approaches rather than a figure it never reaches.
    VCPU_6 = LambdaProfile(
        name="vcpu_6",
        memory_size_mb=10240,
        timeout=Duration.minutes(15),
        description="Lambda's memory ceiling - ~5.79 vCPU",
        vcpus=5.79,
    )

    @classmethod
    def get_profile(cls, profile_type: LambdaProfileType) -> LambdaProfile:
        """Get profile by type.

        Args:
            profile_type: Profile type enum value

        Returns:
            Corresponding LambdaProfile
        """
        profiles = {
            LambdaProfileType.API: cls.API,
            LambdaProfileType.API_PARALLEL: cls.API_PARALLEL,
            LambdaProfileType.BACKGROUND: cls.BACKGROUND,
            LambdaProfileType.HEAVY: cls.HEAVY,
            LambdaProfileType.LONG_IO: cls.LONG_IO,
            LambdaProfileType.LIGHT: cls.LIGHT,
            LambdaProfileType.VCPU_1: cls.VCPU_1,
            LambdaProfileType.VCPU_2: cls.VCPU_2,
            LambdaProfileType.VCPU_4: cls.VCPU_4,
            LambdaProfileType.VCPU_6: cls.VCPU_6,
        }
        return profiles[profile_type]

    @classmethod
    def custom(
        cls,
        name: str,
        memory_size_mb: int,
        timeout_seconds: int,
        description: str = "Custom profile",
        reserved_concurrent_executions: int | None = None,
    ) -> LambdaProfile:
        """Create a custom Lambda profile.

        Args:
            name: Profile name
            memory_size_mb: Memory in MB (128-10240)
            timeout_seconds: Timeout in seconds (1-900)
            description: Profile description
            reserved_concurrent_executions: Optional concurrency limit

        Returns:
            Custom LambdaProfile instance
        """
        # Calculate approximate vCPUs
        vcpus = round(memory_size_mb / 1769, 2)

        return LambdaProfile(
            name=name,
            memory_size_mb=memory_size_mb,
            timeout=Duration.seconds(timeout_seconds),
            description=description,
            vcpus=vcpus,
            reserved_concurrent_executions=reserved_concurrent_executions,
        )
