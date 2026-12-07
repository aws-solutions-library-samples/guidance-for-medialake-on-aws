"""map-items configuration + eligibility validation.

Pure domain module shared by the deploy-time validator and the compiler.
Everything here fails CLOSED: an invalid Map configuration is a deploy
failure, never a runtime surprise.

Current posture:

* **Inline only** — ``execution_mode: distributed`` is reserved and rejected;
  there is no ``auto`` (execution topology never changes invisibly with input
  scale).
* **Chunk caps** — config-service cap 1,000 chunks; absolute Inline ceiling
  5,000, and only when the history budget validates with margin.
* **History budget** — the 25,000-event execution-history quota is a hard
  cap, not a target; the compiler must prove the configured maximum fits.
* **Processor eligibility** — exactly one node per chunk with
  ``map_compatible !== false`` and an EXPLICIT safe ``write_scope``;
  undeclared defaults to ``shared_resource`` and is rejected. Lambda and
  BLOCKING (``human_approval`` / ``task_token``) processors are both eligible —
  an inline Map supports ``.waitForTaskToken``, and a blocking iteration is
  charged its higher history cost rather than excluded.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ABSOLUTE_MAX_ITERATIONS",
    "DEFAULT_MAX_ITERATIONS_CAP",
    "HISTORY_EVENTS_PER_BLOCKING_ITERATION",
    "HISTORY_EVENTS_PER_ITERATION",
    "HISTORY_EVENT_QUOTA",
    "HISTORY_SAFETY_MARGIN",
    "MapConfigError",
    "MapItemsConfig",
    "history_budget_events",
    "is_blocking_processor",
    "parse_map_items_config",
    "validate_history_budget",
    "validate_processor_eligibility",
]

#: Config-service initial cap.
DEFAULT_MAX_ITERATIONS_CAP = 1_000
#: Post-validation absolute Inline ceiling — permitted only when the
#: history budget validates with the reserved safety margin.
ABSOLUTE_MAX_ITERATIONS = 5_000
#: SFN execution-history hard quota.
HISTORY_EVENT_QUOTA = 25_000
#: History events one Inline Map iteration costs. An iteration contributes
#: MapIterationStarted/Succeeded plus the inner Task's Scheduled/Started/
#: Succeeded/StateEntered/StateExited — 7 is the observed envelope.
HISTORY_EVENTS_PER_ITERATION = 7
#: What a BLOCKING iteration costs instead. A ``waitForTaskToken`` task adds
#: TaskSubmitted on the way in and, because the token may be answered minutes or
#: days later, a heartbeat/timeout envelope the synchronous path never pays for.
#: Charged separately rather than raising the flat rate: making every Lambda Map
#: pay a review's cost would shrink the safe iteration ceiling of the fan-outs
#: that do the actual work (embedding, detection) for a case they never hit.
HISTORY_EVENTS_PER_BLOCKING_ITERATION = 12
#: Reserved margin: the rest of the pipeline + retries must also fit.
HISTORY_SAFETY_MARGIN = 0.2

#: Write scopes that are Map-safe today.
_SAFE_WRITE_SCOPES = frozenset({"read_only", "item_isolated", "aggregate_only"})

#: Execution patterns permitted as a Map processor.
#:
#: ``lambda`` is the ordinary case. ``human_approval`` and ``task_token`` are
#: permitted because an INLINE Map genuinely supports ``.waitForTaskToken`` —
#: and this module is inline-only by construction, which is what makes the
#: allowance safe to state. (AWS Distributed Map does NOT support task tokens;
#: if ``execution_mode: distributed`` is ever unreserved, this set must be
#: re-narrowed at the same time, and `parse_map_items_config` rejecting
#: distributed is the only reason that coupling is currently invisible.)
#:
#: Why they were excluded before, and why that was too strict: the original rule
#: read "only lambda is permitted", which made a blocking review
#: ONE-PER-RUN — an identity pipeline could review a single candidate cluster per
#: execution, so a two-hour programme with forty faces needed forty runs. The
#: safety properties that actually matter for a Map processor are write isolation
#: and a bounded history budget, and both are enforced independently below.
#:
#: Still excluded: ``ecs_fargate``, ``agentcore`` and ``eventbridge``. Each hands
#: the work to something whose completion the Map cannot observe per item.
_MAP_ELIGIBLE_PATTERNS = frozenset({"lambda", "human_approval", "task_token"})

#: The subset that blocks on an external answer, and so is charged the higher
#: history cost above.
_BLOCKING_PATTERNS = frozenset({"human_approval", "task_token"})

#: Reduce strategies (manifest always produced; others opt-in).
_REDUCE_STRATEGIES = frozenset({"manifest", "concat", "merge", "stats"})

_CHUNKING_STRATEGIES = frozenset({"size", "count"})


class MapConfigError(ValueError):
    """Invalid map-items configuration — a deploy-time contract failure."""


def _int_field(configuration: dict[str, Any], key: str, default: int) -> int:
    """Coerce a numeric config field, or fail as :class:`MapConfigError`.

    ``configuration`` is arbitrary author JSON (``NodeConfig.configuration`` is
    ``dict[str, Any]`` with no schema), so a bare ``int(...)`` here raises a plain
    ``ValueError``/``TypeError`` for ``{"max_concurrency": "five"}`` — breaking
    this module's documented promise to raise ONLY ``MapConfigError``. That
    matters beyond tidiness: ``MapConfigError`` subclasses ``ValueError``, not the
    other way round, so ``except MapConfigError`` at the deploy call site does not
    catch a plain ``ValueError``, and the escaping exception used to strand the
    pipeline row in ``provisioning``.

    An explicitly-provided ``0`` is returned AS ZERO, not swapped for the default:
    ``tolerate_percent: 0`` and ``initial_jitter_ms: 0`` are meaningful values, and
    ``max_concurrency: 0`` is an author error the range check below reports rather
    than something to paper over with 5. Only ``None`` and ``""`` (absent, or
    cleared by a form) fall back to the default.
    """
    raw = configuration.get(key, default)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        # bool is an int subclass; accepting it would silently read True as 1.
        raise MapConfigError(f"{key} must be a number, got a boolean")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if raw != int(raw):
            raise MapConfigError(f"{key} must be a whole number, got {raw!r}")
        return int(raw)
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError as exc:
            raise MapConfigError(f"{key} must be a number, got {raw!r}") from exc
    raise MapConfigError(f"{key} must be a number, got {type(raw).__name__}")


def _dict_field(configuration: dict[str, Any], key: str) -> dict[str, Any]:
    """Read a nested object, or fail as :class:`MapConfigError`.

    ``configuration.get(key) or {}`` handles absent and null, but a list or
    string reaches the following ``.get(...)`` and raises ``AttributeError`` —
    again escaping the documented contract.
    """
    raw = configuration.get(key)
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, dict):
        raise MapConfigError(f"{key} must be an object, got {type(raw).__name__}")
    return raw


@dataclass(frozen=True)
class MapItemsConfig:
    """Validated map-items node configuration."""

    items_path: str
    chunking_strategy: str  # size | count
    chunk_size: int | None
    chunk_count: int | None
    max_concurrency: int
    max_iterations: int
    processor_instance_id: str
    failure_mode: str  # fail_fast | tolerate
    tolerate_percent: int
    reduce_strategy: str
    min_items: int | None
    initial_jitter_ms: int
    chunk_key_path: str | None = None
    extra_reduce: tuple[str, ...] = field(default_factory=tuple)


def history_budget_events(
    max_iterations: int, *, base_events: int = 1_000, blocking: bool = False
) -> int:
    """Worst-case history events for a configured Map (history budget check).

    ``blocking`` charges the ``waitForTaskToken`` envelope instead of the plain
    Task one. Defaulting it to False keeps every existing caller's arithmetic
    unchanged — the flat rate is still what a Lambda fan-out pays.
    """
    per_iteration = (
        HISTORY_EVENTS_PER_BLOCKING_ITERATION if blocking else HISTORY_EVENTS_PER_ITERATION
    )
    return base_events + max_iterations * per_iteration


def parse_map_items_config(configuration: dict[str, Any]) -> MapItemsConfig:
    """Parse + validate a map-items node configuration; fail closed.

    Raises :class:`MapConfigError` with the offending rule — the deploy
    validator surfaces it under the ``contract`` error class.
    """
    execution_mode = str(configuration.get("execution_mode", "inline") or "inline")
    if execution_mode != "inline":
        raise MapConfigError(
            f"execution_mode {execution_mode!r} is reserved; only 'inline' is supported"
        )

    items_path = str(configuration.get("items_path") or "").strip()
    if not items_path:
        raise MapConfigError("items_path is required")

    chunking = _dict_field(configuration, "chunking")
    strategy = str(chunking.get("strategy") or "").strip()
    if strategy not in _CHUNKING_STRATEGIES:
        raise MapConfigError(f"chunking.strategy must be one of {sorted(_CHUNKING_STRATEGIES)}")
    chunk_size = chunking.get("chunk_size")
    chunk_count = chunking.get("chunk_count")
    if strategy == "size":
        if chunk_count is not None:
            raise MapConfigError("chunking.chunk_count is exclusive with strategy=size")
        if not isinstance(chunk_size, int) or chunk_size < 1:
            raise MapConfigError("strategy=size requires a positive integer chunk_size")
    else:  # count
        if chunk_size is not None:
            raise MapConfigError("chunking.chunk_size is exclusive with strategy=count")
        if not isinstance(chunk_count, int) or chunk_count < 1:
            raise MapConfigError("strategy=count requires a positive integer chunk_count")

    max_concurrency = _int_field(configuration, "max_concurrency", 5)
    if not 1 <= max_concurrency <= 40:
        # Inline Map shares parent history and has a 40-iteration ceiling.
        raise MapConfigError("max_concurrency must be between 1 and 40 for Inline mode")

    max_iterations = _int_field(configuration, "max_iterations", DEFAULT_MAX_ITERATIONS_CAP)
    if not 1 <= max_iterations <= ABSOLUTE_MAX_ITERATIONS:
        raise MapConfigError(f"max_iterations must be between 1 and {ABSOLUTE_MAX_ITERATIONS}")
    if max_iterations > DEFAULT_MAX_ITERATIONS_CAP:
        # Above the config-service cap, the history budget must prove it fits
        # WITH the reserved safety margin.
        budget = history_budget_events(max_iterations)
        ceiling = int(HISTORY_EVENT_QUOTA * (1 - HISTORY_SAFETY_MARGIN))
        if budget > ceiling:
            raise MapConfigError(
                f"max_iterations={max_iterations} needs ~{budget} history events; "
                f"the validated ceiling is {ceiling} ({HISTORY_EVENT_QUOTA} quota "
                f"with {int(HISTORY_SAFETY_MARGIN * 100)}% margin)"
            )

    processor = _dict_field(configuration, "processor")
    processor_instance_id = str(processor.get("node_instance_id") or "").strip()
    if not processor_instance_id:
        raise MapConfigError("processor.node_instance_id is required")

    failure_policy = _dict_field(configuration, "failure_policy")
    failure_mode = str(failure_policy.get("mode", "fail_fast") or "fail_fast")
    if failure_mode not in ("fail_fast", "tolerate"):
        raise MapConfigError("failure_policy.mode must be fail_fast or tolerate")
    tolerate_percent = _int_field(failure_policy, "tolerate_percent", 0)
    if failure_mode == "tolerate" and not 1 <= tolerate_percent <= 100:
        raise MapConfigError("failure_policy.tolerate_percent must be 1-100 for tolerate mode")

    reduce_config = _dict_field(configuration, "reduce")
    reduce_strategy = str(reduce_config.get("strategy", "manifest") or "manifest")
    if reduce_strategy not in _REDUCE_STRATEGIES:
        raise MapConfigError(f"reduce.strategy must be one of {sorted(_REDUCE_STRATEGIES)}")

    min_items = configuration.get("min_items")
    if min_items is not None and (not isinstance(min_items, int) or min_items < 1):
        raise MapConfigError("min_items must be a positive integer when set")

    initial_jitter_ms = _int_field(configuration, "initial_jitter_ms", 0)
    if not 0 <= initial_jitter_ms <= 10_000:
        raise MapConfigError("initial_jitter_ms must be between 0 and 10000")
    if "spacing_ms" in configuration:
        # Spacing_ms is REMOVED — it claimed global rate limiting that a
        # per-iteration sleep cannot deliver.
        raise MapConfigError("spacing_ms is not supported; use initial_jitter_ms")

    return MapItemsConfig(
        items_path=items_path,
        chunking_strategy=strategy,
        chunk_size=chunk_size if strategy == "size" else None,
        chunk_count=chunk_count if strategy == "count" else None,
        max_concurrency=max_concurrency,
        max_iterations=max_iterations,
        processor_instance_id=processor_instance_id,
        failure_mode=failure_mode,
        tolerate_percent=tolerate_percent,
        reduce_strategy=reduce_strategy,
        min_items=min_items,
        initial_jitter_ms=initial_jitter_ms,
        chunk_key_path=(chunking.get("chunk_key_path") or None),
    )


#: Map chunk I/O (``chunks/{index}/input.json`` in, ``output.json`` / ``failure.json``
#: out) exists only in the Python middleware. A processor on any other runtime would
#: read the node's shared input and overwrite the shared output from every iteration.
MAP_PROCESSOR_RUNTIME_PREFIX = "python"


def validate_processor_eligibility(processor_manifest: dict[str, Any], *, node_type: str) -> None:
    """Processor eligibility — fail closed on undeclared safety.

    ``write_scope`` undeclared → ``shared_resource`` → rejected. No node is
    Map-eligible until its manifest explicitly declares safe behavior.

    A BLOCKING processor (``human_approval`` / ``task_token``) is eligible: an
    inline Map supports ``.waitForTaskToken``, and one open token per item is
    exactly what fanning a review over candidates means. What makes it safe is
    unchanged and still checked here — write isolation — plus the history budget
    the caller validates, which charges a blocking iteration its real cost.
    """
    execution_pattern = str(processor_manifest.get("execution_pattern", "") or "").lower()
    if execution_pattern not in _MAP_ELIGIBLE_PATTERNS:
        raise MapConfigError(
            f"processor {node_type!r} has execution_pattern "
            f"{execution_pattern or 'unset'!r} — a Map processor must be one of "
            f"{sorted(_MAP_ELIGIBLE_PATTERNS)} (agent, container and event-driven "
            "processors are excluded: the Map cannot observe their completion per item)"
        )
    if processor_manifest.get("map_compatible") is False:
        raise MapConfigError(f"processor {node_type!r} declares map_compatible=false")
    runtime = str(processor_manifest.get("runtime") or "python3.13")
    if not runtime.startswith(MAP_PROCESSOR_RUNTIME_PREFIX):
        raise MapConfigError(
            f"processor {node_type!r} runs on {runtime!r} — only the Python middleware "
            "reads a chunk's input and writes its output under the map run "
            "(chunks/{index}/), so a Map processor must be a Python node"
        )

    write_scope = str(processor_manifest.get("write_scope") or "shared_resource")
    if write_scope not in _SAFE_WRITE_SCOPES:
        raise MapConfigError(
            f"processor {node_type!r} write_scope is {write_scope!r} — undeclared "
            "defaults to shared_resource and is rejected; declare "
            "read_only | item_isolated | aggregate_only in the node manifest"
        )


def validate_history_budget(max_iterations: int, *, blocking: bool = False) -> None:
    """Prove a Map's worst-case history fits the quota, given its processor kind.

    Separate from :func:`parse_map_items_config` because that function only sees the
    map-items configuration, which names the processor by instance id and cannot know
    its execution pattern. The deploy validator has both, so the blocking-aware check
    belongs there — and running it unconditionally (not only above the config-service
    cap) is the point: a blocking Map can exhaust the quota at an iteration count a
    Lambda Map would sail through, so "under the default cap" is no longer sufficient
    evidence on its own.
    """
    budget = history_budget_events(max_iterations, blocking=blocking)
    ceiling = int(HISTORY_EVENT_QUOTA * (1 - HISTORY_SAFETY_MARGIN))
    if budget > ceiling:
        kind = "blocking" if blocking else "lambda"
        raise MapConfigError(
            f"max_iterations={max_iterations} with a {kind} processor needs ~{budget} "
            f"history events; the validated ceiling is {ceiling} ({HISTORY_EVENT_QUOTA} "
            f"quota with {int(HISTORY_SAFETY_MARGIN * 100)}% margin). Lower "
            "max_iterations, or split the fan-out across runs."
        )


def is_blocking_processor(processor_manifest: dict[str, Any]) -> bool:
    """Whether this processor blocks on an external answer per item.

    Separate from eligibility so the history budget can charge it correctly
    without every caller re-deriving the pattern set.
    """
    pattern = str(processor_manifest.get("execution_pattern", "") or "").lower()
    return pattern in _BLOCKING_PATTERNS
