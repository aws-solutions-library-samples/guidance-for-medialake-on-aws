"""ONNX Runtime session bootstrap for Lambda.

Baked into the ``onnx-runtime-base`` image. It contains no model and no handler — the
image is a runtime, and every model-specific fact reaches it from SSM at cold start.

The problem this module exists for
---------------------------------
ONNX Runtime defaults ``intra_op_num_threads`` to 0, which means "use every core you
can see". Inside Lambda, the cores it can see belong to the **host**, not to the
function: a 1,024 MB function on a 64-core host will spin up 64 intra-op threads for
roughly half a vCPU of actual entitlement. The result is not a crash, which is what
makes it expensive — it is a function that is slower than a single-threaded one, burns
its budget on context switches, and looks like "ONNX is slow on ARM".

So the thread count must be derived from the function's own memory allocation, because
that is the only thing Lambda's CPU entitlement is a function of: **1 vCPU per
1,792 MB**, allocated proportionally. This is also why the sizing has to be a runtime
computation rather than a Dockerfile constant — one image serves every model and every
Lambda profile, so the image cannot know its own entitlement.

``intra_op_threads`` is deliberately a pure function of an integer so it is testable
without onnxruntime, without a Lambda, and without an ARM host — none of which are
available where this repo's tests run.

On the OpenMP variables
-----------------------
Pinning the thread count is necessary but not sufficient: the OpenMP runtime ONNX
Runtime links against does its own core detection and, by default, **spins** while
waiting for work (``OMP_WAIT_POLICY=ACTIVE``). Spinning on a fractional-vCPU function
competes with the very work it is waiting for. Both variables are set in the Dockerfile
rather than here because OpenMP reads them at library load, which happens on the first
``import onnxruntime`` — before any code in this module could set them.
"""

from __future__ import annotations

import os
from typing import Any

#: Lambda's CPU entitlement constant: one full vCPU per 1,792 MB of configured memory,
#: allocated proportionally below that. Not a tunable — it is AWS's documented ratio.
LAMBDA_MB_PER_VCPU = 1792

#: The floor. A function below one vCPU of entitlement still has to run inference, and
#: zero threads is not a configuration ONNX Runtime accepts.
MIN_INTRA_OP_THREADS = 1

#: Env var Lambda always sets with the configured memory size, used when no context
#: object is available (module import, a warm-path helper, a local smoke test).
MEMORY_ENV_VAR = "AWS_LAMBDA_FUNCTION_MEMORY_SIZE"


def intra_op_threads(memory_limit_mb: int | str) -> int:
    """Size ONNX Runtime's intra-op thread pool from the function's memory allocation.

    Floors rather than rounds: one thread per FULL vCPU of entitlement. Rounding up
    would put two threads on a 1.4-vCPU function, which is the contention this whole
    module exists to avoid — and the cost is asymmetric, since an unused fraction of a
    vCPU is idle capacity while an oversubscribed thread pool actively slows the work.

    Args:
        memory_limit_mb: The function's configured memory. Accepts ``int`` (what
            ``context.memory_limit_in_mb`` gives) or ``str`` (what the env var gives),
            so callers never have to remember which source they are holding.

    Returns:
        Thread count, at least :data:`MIN_INTRA_OP_THREADS`.

    Raises:
        ValueError: If the value is not a positive integer. Refused rather than
            defaulted: a silent fallback here reintroduces exactly the
            unknown-thread-count problem the function was written to remove, and it
            would do so invisibly.
    """
    try:
        memory_mb = int(memory_limit_mb)
    except (TypeError, ValueError):
        raise ValueError(
            f"memory_limit_mb must be an integer number of megabytes, got {memory_limit_mb!r}"
        ) from None
    if memory_mb <= 0:
        raise ValueError(f"memory_limit_mb must be positive, got {memory_mb}")
    return max(MIN_INTRA_OP_THREADS, memory_mb // LAMBDA_MB_PER_VCPU)


def resolve_memory_limit_mb(context: Any | None = None) -> int:
    """Read the function's configured memory from the context, else from the env.

    The context is preferred because it is unambiguous and always present on an
    invocation. The env var is the fallback for code that runs at module import, where
    there is no context yet but the allocation is already fixed.

    Raises:
        ValueError: If neither source yields a usable value — meaning this is not
            running in Lambda, and guessing an entitlement would be a fiction.
    """
    if context is not None:
        raw = getattr(context, "memory_limit_in_mb", None)
        if raw is not None:
            return int(raw)
    env_value = os.environ.get(MEMORY_ENV_VAR)
    if env_value:
        return int(env_value)
    raise ValueError(
        f"Cannot determine the function's memory allocation: no context object and "
        f"{MEMORY_ENV_VAR} is unset. Pass a Lambda context, or set the variable when "
        "running outside Lambda."
    )


def build_session_options(memory_limit_mb: int | str) -> Any:
    """Build ``onnxruntime.SessionOptions`` sized for this function.

    ``onnxruntime`` is imported lazily, on purpose. It is a ~200 MB native dependency
    present only inside the built image, and importing it at module scope would make
    this module — including :func:`intra_op_threads`, the part with the actual logic —
    unimportable anywhere it can be tested.

    ``inter_op_num_threads`` is fixed at 1 rather than sized: it parallelises across
    independent subgraphs, and the models this runtime serves are single-branch vision
    encoders where a second inter-op thread only adds a scheduler.
    """
    import onnxruntime as ort  # noqa: PLC0415 — see docstring

    options = ort.SessionOptions()
    options.intra_op_num_threads = intra_op_threads(memory_limit_mb)
    options.inter_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    # The model is a read-only artifact downloaded to /tmp; no profiling, no
    # generated files. Lambda's /tmp is small and shared across invocations.
    options.enable_profiling = False
    return options


def make_session(model_path: str, context: Any | None = None) -> Any:
    """Create a CPU inference session for ``model_path``, sized for this function.

    The CPU provider is named explicitly rather than left to the default provider
    list. On a CPU-only image the two are the same today, but an implicit list means a
    future base image that happens to ship a GPU provider would silently change which
    kernels run — and therefore change the embeddings, which are compared against
    committed reference vectors by tolerance.
    """
    import onnxruntime as ort  # noqa: PLC0415 — see build_session_options

    memory_limit_mb = resolve_memory_limit_mb(context)
    return ort.InferenceSession(
        model_path,
        sess_options=build_session_options(memory_limit_mb),
        providers=["CPUExecutionProvider"],
    )
