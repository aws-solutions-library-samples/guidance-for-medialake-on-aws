"""The seam to the intent-router Lambda: bounded, cached, and never raising.

Same contract as ``rerank_gateway``, which this follows deliberately: **this module never
raises.** A seam that cannot answer returns ``None``, and the route fuses with the search
profile's static weights — which is a correct hybrid search, not a degraded one. Routing is an
enhancement over an already-good ordering, so any failure that became a 5xx would trade a
correct result for no result. There is no routing failure worth failing a search over.

WHY THE ANSWER IS CACHED, AND WHY THAT IS NOT AN OPTIMISATION
-------------------------------------------------------------
The router is not deterministic. Measured over 6 runs of each of 4 queries at temperature 0:
the argmax modality never moved, but two queries returned two distinct weight sets differing
by one 0.1 step on a non-winning modality. The cause is float non-associativity in llama.cpp's
batched prefill combined with its prefix-cache reuse, and removing it would mean giving up that
reuse.

That collides with a guarantee ``content_search`` relies on: a result-set cache miss on page 2
re-runs the query, and the re-run is expected to reproduce page 1's ordering exactly. With an
unstable router it would not, and page 2 would show rows page 1 had already shown or skipped —
silently.

So the answer is cached server-side, keyed on the only things it depends on: the tenant, the
query text and the prompt version. A re-run therefore reuses the SAME weights and the ordering
is reproducible again. The latency saving (~1.5 s per re-run) is real but incidental; the
reason is correctness.

The cache deliberately does NOT live in the cursor. ``_decode_offset``'s contract is that the
cursor carries the offset and nothing else, precisely because it is unsigned — anything in it
is client-controllable, and channel weights in a forged cursor would let a caller dictate the
ranking.

WHERE THE ROUTER COMES FROM
---------------------------
The router is a runtime model: the package
with the closed ``platformBinding: search-intent-router``, installed through the runtime API,
always named ``{prefix}-{env}-model-search-intent-router``. CDK grants this service exactly
that function's ``live`` alias and passes its ARN (``SEARCH_INTENT_ROUTER_FUNCTION``). Before
each use (cached for 60 s, the runtime descriptor TTL) the gateway reads the function's
Deployment from ``models-runtime`` by its name (``endpoint-index``): it routes only to a
``ready`` Deployment whose target descriptor names exactly that alias, and the Deployment's
installation and serving version are the answer-cache namespace, so an upgrade or a reinstall
never reuses another artifact's answers. "Not installed" is a missing row, read as ``None`` like
any other unavailability.

"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config
from domain.modality_mapping import ROUTER_MODALITIES

logger = Logger(child=True)

__all__ = [
    "DEFAULT_ROUTER_BUDGET_MS",
    "ROUTER_BUDGET_MS",
    "ROUTER_FUNCTION_ENV",
    "RouterAnswer",
    "normalized",
    "route_query",
]

#: Env var holding the bound router's ``live`` alias ARN (the only function this service may
#: invoke), and the runtime table its Deployment is read from.
ROUTER_FUNCTION_ENV = "SEARCH_INTENT_ROUTER_FUNCTION"
RUNTIME_TABLE_ENV = "MODELS_RUNTIME_TABLE_NAME"
#: ``models-runtime``'s index on the serving resource name (``table_schema.ENDPOINT_INDEX``).
ENDPOINT_INDEX = "endpoint-index"
#: How long a resolution (or "not installed") is reused: the runtime descriptor TTL.
RESOLVE_TTL_SECONDS = 60

#: Env var that switches routing off without redeploying the router. Absent or anything other
#: than ``"true"`` leaves it off, so enabling it is an explicit act.
ROUTER_ENABLED_ENV = "SEARCH_INTENT_ROUTER_ENABLED"

#: Env var overriding the latency budget below.
ROUTER_BUDGET_MS_ENV = "SEARCH_INTENT_ROUTER_BUDGET_MS"

#: How far a router answer's weights may sum from 1.0 before the plan says it was
#: renormalized. The prompt asks for weights summing to 1; the parser rescales either way
#: (RRF is invariant to a common positive scale), but the drift is reported.
RENORMALIZE_TOLERANCE = 0.05

#: The prompt version sent with every query. Part of the TRAINED format, so it is a constant
#: here rather than a tunable — see the router image's ``routing.build_user_turn``.
PROMPT_VERSION = "v1"

#: Default wall-clock budget for the whole stage, including the router lookup and the cache read.
#:
#: MEASURED ON REAL HARDWARE, and the number that matters is not the one a laptop reports.
#: Generation took 3.9–6.5 s on a warm, provisioned arm64 function at 2 vCPU (3538 MB, max
#: memory used 793 MB — it is CPU-bound, not memory-bound). An earlier 1.5 s figure came from
#: an Apple Silicon dev machine and was roughly 3x optimistic, which made a 2500 ms budget
#: abandon EVERY call: the deployment fused with profile weights on every query and said so
#: only in a log line, so the feature was inert while looking configured.
#:
#: Set to 8000 ms, above the measured maximum, because a default that abandons every call
#: makes ``consult_on_query`` a no-op — the flag would read as enabled and change nothing,
#: which is the failure this whole investigation started from. Routing is off unless an
#: operator deliberately turns it on, so this only costs latency where someone asked for
#: it, and only on a cache MISS: a repeat of the same query is served from the answer cache
#: in single-digit milliseconds (measured 6 ms against 3377 ms cold).
#:
#: It is a ceiling, not a target. Bringing generation itself down — fewer output tokens, or
#: more vCPUs, since the function is CPU-bound at 793 MB of 3538 MB — is the change that
#: makes routing cheap rather than merely possible, and it needs its own measurement.
DEFAULT_ROUTER_BUDGET_MS = 8000


def _budget_ms() -> int:
    """The configured budget, or the default when unset or unusable.

    Read at import rather than per call because the boto client's ``read_timeout`` is derived
    from it and that client is built once: a per-call value would drift from the socket
    timeout actually in force, so the number reported would not be the number applied.
    Changing it therefore takes effect on the next cold start.
    """
    raw = os.environ.get(ROUTER_BUDGET_MS_ENV, "").strip()
    if not raw:
        return DEFAULT_ROUTER_BUDGET_MS
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "ignoring non-numeric %s=%r; using %d ms",
            ROUTER_BUDGET_MS_ENV,
            raw,
            DEFAULT_ROUTER_BUDGET_MS,
        )
        return DEFAULT_ROUTER_BUDGET_MS
    if value <= 0:
        # Zero would make every call time out instantly, which is indistinguishable from the
        # router being off but costs an invocation to discover. Refuse it as a value rather
        # than honouring a setting nobody can have meant.
        logger.warning(
            "ignoring non-positive %s=%d; using %d ms",
            ROUTER_BUDGET_MS_ENV,
            value,
            DEFAULT_ROUTER_BUDGET_MS,
        )
        return DEFAULT_ROUTER_BUDGET_MS
    return value


ROUTER_BUDGET_MS = _budget_ms()

#: Boto client config. The read timeout is the budget: a socket that outlives it is spending
#: time the route has already given up on.
_BOTO_CONFIG = Config(
    retries={"max_attempts": 1, "mode": "standard"},
    connect_timeout=1,
    read_timeout=ROUTER_BUDGET_MS / 1000.0,
)

#: How long a routed answer is reused. Comfortably longer than a result set's own TTL, because
#: its whole job is to survive a result-set cache miss — an answer that expired first would
#: leave exactly the gap it exists to close.
ANSWER_TTL_SECONDS = 3600

_lambda_client: Any = None
_dynamodb_client: Any = None


@dataclass(frozen=True)
class _Resolved:
    """The routable router: its alias ARN and the served artifact namespace."""

    function: str
    artifact: str


#: ``(resolution or None, monotonic expiry)``: the negative answer is cached too, so a
#: deployment with no router installed pays one Query per TTL, not one per search.
_resolution: tuple[_Resolved | None, float] | None = None


@dataclass(frozen=True)
class RouterAnswer:
    """One routed answer, as read from the router or from the cache."""

    #: Modality → weight, over :data:`ROUTER_MODALITIES`.
    weights: dict[str, float]
    #: The model's free-text explanation, for the search plan. Never acted on.
    reasoning: str | None = None
    #: Which model answered, so a weight set is attributable to a re-pinnable artifact.
    model_id: str | None = None
    #: Whether this came from the cache. Reported in the plan: two requests on the same query
    #: must be explicable, and "cached" is the reason they agree.
    cached: bool = False
    latency_ms: int = 0
    #: The prompt version the answer was generated under.
    prompt_version: str | None = None
    #: The served artifact namespace the answer was cached under (installation and version).
    model_artifact: str | None = None
    #: Whether the model's weights summed outside ``1 ± RENORMALIZE_TOLERANCE`` and were
    #: rescaled to sum to 1.
    renormalized: bool = False


def _clients() -> tuple[Any, Any]:
    global _lambda_client, _dynamodb_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda", config=_BOTO_CONFIG)
    if _dynamodb_client is None:
        _dynamodb_client = boto3.client("dynamodb", config=_BOTO_CONFIG)
    return _lambda_client, _dynamodb_client


def _function_name_of(alias_arn: str) -> str:
    """``arn:…:function:<name>:live`` → ``<name>``."""
    parts = alias_arn.split(":")
    return parts[6] if len(parts) >= 8 and parts[5] == "function" else ""


def _resolve() -> _Resolved | None:
    """The bound router when its Deployment is ready on exactly the granted alias, else ``None``."""
    global _resolution
    now = time.monotonic()
    if _resolution is not None and _resolution[1] > now:
        return _resolution[0]
    resolved = _read_resolution()
    _resolution = (resolved, now + RESOLVE_TTL_SECONDS)
    return resolved


def _read_resolution() -> _Resolved | None:
    expected = os.environ.get(ROUTER_FUNCTION_ENV, "").strip()
    table = os.environ.get(RUNTIME_TABLE_ENV, "").strip()
    name = _function_name_of(expected)
    if not (expected and table and name):
        logger.debug("no intent-router function or runtime table configured; routing is off")
        return None
    _, dynamodb = _clients()
    try:
        rows = dynamodb.query(
            TableName=table,
            IndexName=ENDPOINT_INDEX,
            KeyConditionExpression="endpoint_name = :e",
            ExpressionAttributeValues={":e": {"S": name}},
        ).get("Items", [])
    except Exception as exc:  # noqa: BLE001 — an unreadable table is "no router", not an error
        logger.info("intent router lookup failed (%s); fusing with profile weights", exc)
        return None
    live = [r for r in rows if r.get("status", {}).get("S") == "ready"]
    if len(live) != 1:
        logger.info("intent router %s is not ready (%d live rows)", name, len(live))
        return None
    row = live[0]
    descriptor = row.get("target_descriptor", {}).get("M", {})
    alias = descriptor.get("function_alias_arn", {}).get("S", "")
    if alias != expected:
        # The table names another function than the one this service is granted: refuse it
        # rather than invoke something the grant would refuse anyway, and say why.
        logger.warning("intent router descriptor names %s, not %s; not routing", alias, expected)
        return None
    version = row.get("current_version", {}).get("S", "")
    installation = row.get("installation_id", {}).get("S", "")
    return _Resolved(function=expected, artifact=f"{installation}@{version}")


def is_enabled() -> bool:
    """Whether routing is switched on for this deployment.

    Checked before anything else so a disabled deployment pays nothing — not a table read, not
    a cache read. Default OFF: the router changes ranking, so turning it on should be a
    deliberate act rather than a consequence of deploying.
    """
    return os.environ.get(ROUTER_ENABLED_ENV, "").strip().lower() == "true"


def answer_cache_key(
    query_text: str, prompt_version: str = PROMPT_VERSION, artifact: str | None = None
) -> str:
    """A stable key for one routed answer.

    Hashes only what the answer depends on: the normalized query, the prompt version and
    the served model artifact. NOT
    the profile, the filters or the page — the router never sees any of those, so keying on them
    would fragment the cache and defeat the reproducibility it exists to provide.
    """
    payload = json.dumps(
        {
            "v": 2,
            "q": " ".join((query_text or "").split()).lower(),
            "pv": prompt_version,
            "m": artifact or "",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _usable_weights(payload: Any) -> dict[str, float] | None:
    """The four weights from a router response, or ``None`` if it did not answer usefully.

    Re-validated here rather than trusted: the router already refuses a malformed generation and
    returns an empty map, so this is defence in depth against a response shape changing on the
    other side of an invocation boundary this module does not control.
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("degraded"):
        logger.info("intent router degraded: %s (%s)", payload.get("reason"), payload.get("detail"))
        return None
    raw = payload.get("weights")
    if not isinstance(raw, dict) or not raw:
        return None

    weights: dict[str, float] = {}
    for modality in ROUTER_MODALITIES:
        value = raw.get(modality)
        # bool is an int in Python, so a stray `true` would otherwise read as the weight 1.0.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if number != number or number < 0 or number in (float("inf"), float("-inf")):
            return None
        weights[modality] = number
    if sum(weights.values()) <= 0:
        # All-zero suppresses every channel rather than ranking them. Treated as no answer.
        return None
    return weights


def normalized(weights: dict[str, float]) -> tuple[dict[str, float], bool]:
    """``weights`` rescaled to sum to 1, and whether the input drifted beyond tolerance.

    Rank-invariant (fusion rescales to mean 1.0 again), so this changes no ordering; it
    makes the recorded answer match the prompt's contract and reports when it did not.
    """
    total = sum(weights.values())
    drifted = abs(total - 1.0) > RENORMALIZE_TOLERANCE
    return {k: v / total for k, v in weights.items()}, drifted


def route_query(
    query_text: str,
    *,
    tenant_id: str,
    answer_store: Any | None = None,
) -> RouterAnswer | None:
    """Ask the router how to weight this query's modalities, or ``None``.

    Args:
        query_text: The user's query. An empty one is not routed — there is nothing to route.
        tenant_id: Partitions the answer cache. The answer does not depend on the tenant, but
            the cache lives in a tenant-partitioned table and reading across partitions to save
            a model call is not a trade worth making.
        answer_store: Module exposing ``load_router_answer`` / ``save_router_answer``. Injected
            for tests; defaults to the result-set store, which already owns a
            tenant-partitioned table with a TTL.

    Returns:
        A :class:`RouterAnswer`, or ``None`` for every form of unavailability — disabled, no
        router deployed, a timeout, a malformed response. The caller fuses with the profile's
        static weights in that case, which is a correct search.
    """
    started = time.monotonic()
    if not query_text or not query_text.strip():
        return None
    if not is_enabled():
        return None

    if answer_store is None:
        from infra import result_set_store as answer_store  # noqa: PLC0415 — avoids a cycle

    resolved = _resolve()
    if resolved is None:
        return None
    key = answer_cache_key(query_text, artifact=resolved.artifact)

    # Cache first, and not only for latency: reusing the answer is what makes a re-run
    # reproduce an earlier page's ordering despite the model being non-deterministic.
    try:
        cached = answer_store.load_router_answer(tenant_id, key)
    except Exception as exc:  # noqa: BLE001 — a cache failure must not cost the route
        logger.info("router answer cache read failed (%s); asking the router", exc)
        cached = None
    if cached is not None:
        weights = _usable_weights(cached)
        if weights is not None:
            weights, drifted = normalized(weights)
            return RouterAnswer(
                weights=weights,
                reasoning=cached.get("reasoning"),
                model_id=cached.get("modelId"),
                cached=True,
                latency_ms=int((time.monotonic() - started) * 1000),
                prompt_version=cached.get("promptVersion") or PROMPT_VERSION,
                model_artifact=cached.get("modelArtifact") or resolved.artifact,
                renormalized=bool(cached.get("renormalized")) or drifted,
            )

    lambda_client, _ = _clients()
    try:
        response = lambda_client.invoke(
            FunctionName=resolved.function,
            InvocationType="RequestResponse",
            Payload=json.dumps({"query": query_text, "promptVersion": PROMPT_VERSION}).encode(),
        )
        # A function ERROR is reported in a header, not as an exception. Without this check a
        # handler traceback would be parsed as a weight map, find no weights, and be reported as
        # "no answer" — losing the fact that the router actually failed.
        if response.get("FunctionError"):
            logger.warning(
                "intent router returned a function error: %s",
                response["Payload"].read()[:500],
            )
            return None
        payload = json.loads(response["Payload"].read() or b"{}")
    except Exception as exc:  # noqa: BLE001 — see the module docstring
        logger.warning("intent router invocation failed (%s); fusing with profile weights", exc)
        return None

    weights = _usable_weights(payload)
    if weights is None:
        return None
    weights, drifted = normalized(weights)

    answer = RouterAnswer(
        weights=weights,
        reasoning=payload.get("reasoning"),
        model_id=payload.get("modelId"),
        cached=False,
        latency_ms=int((time.monotonic() - started) * 1000),
        prompt_version=PROMPT_VERSION,
        model_artifact=resolved.artifact,
        renormalized=drifted,
    )

    # Best effort. A failed write costs the NEXT re-run its reproducibility, which is a real
    # cost — but failing the search over an unwritten cache entry is a worse one.
    try:
        answer_store.save_router_answer(
            tenant_id,
            key,
            {
                "weights": answer.weights,
                "reasoning": answer.reasoning,
                "modelId": answer.model_id,
                "promptVersion": PROMPT_VERSION,
                "modelArtifact": answer.model_artifact,
                "renormalized": answer.renormalized,
            },
            ttl_seconds=ANSWER_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("router answer cache write failed (%s)", exc)

    return answer


def _reset_for_tests() -> None:
    """Clear the memoised clients and resolution.

    Named for what it is. The memoisation is per execution environment in production, which in a
    test process means one test's "no router configured" would be every later test's answer.
    """
    global _lambda_client, _dynamodb_client, _resolution
    _lambda_client = None
    _dynamodb_client = None
    _resolution = None
