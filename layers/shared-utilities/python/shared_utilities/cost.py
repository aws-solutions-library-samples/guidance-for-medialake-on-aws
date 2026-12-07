"""The one definition of a cost fact, and the only place money arithmetic happens.

Every domain records the cost of what IT consumed, into ITS OWN store. Nothing
here talks to AWS, so this module is importable from a pure domain layer.

WHY THIS IS SHARED AND THE STORES ARE NOT
-----------------------------------------
Cost facts from different domains are merged downstream — by querying each
domain's published Iceberg export, never by reading another domain's operational
store. A view cannot reconcile fields that do not line up, so the fact shape,
the numeric type, and the rounding all have to be defined exactly once. That is
this module. It lives in the shared middleware layer, which
``PythonLambdaConstruct._build_layers()`` attaches to every Lambda, so adding to
it needs no per-domain wiring.

What is deliberately NOT here: the rates. Rates are dynamic, per-region and
versioned; they arrive from the pricing API (see ``shared_utilities.rates``) and
are passed in. A rate literal in code is a rate that needs a deploy to correct,
and cannot differ per region.

THREE RULES THAT THE MERGE DEPENDS ON
-------------------------------------
1. ``Decimal`` end to end. One domain doing float arithmetic makes cross-domain
   sums disagree by amounts nobody can explain.
2. ``fact_id`` is deterministic. The same unit of work recorded by two domains
   yields the same id, so the conformed view deduplicates instead of double
   counting. This is the difference between a merge and a guess.
3. ``cost.status`` is explicit. "We spent nothing" and "we could not price it"
   must never be the same value downstream. Mirrors ``CostResult.reason ==
   'PRICING_UNAVAILABLE'`` in the Models domain's TypeScript cost calculator.

Usage:
    from shared_utilities.cost import (
        CostDimension, CostFact, TokenRate, apply_token_rate, make_fact_id,
    )

    rate = TokenRate(input_per_1k="0.003", output_per_1k="0.015",
                     rate_version="2026-08-01#1", effective_from="2026-08-01")
    amount = apply_token_rate(18459, 666, rate)
    fact = CostFact.priced(
        tenant_id="t-123",
        dimension=CostDimension.MODEL_TOKENS,
        source_service="agents-runtime",
        caller_context={"agent_id": "a-1", "session_id": "s-1", "turn_id": "3"},
        provider="bedrock",
        resource_id="anthropic.claude-sonnet-4-5-20250929-v1:0",
        region="us-east-1",
        quantity={"input_tokens": 18459, "output_tokens": 666},
        amount=amount,
        rate=rate,
    )
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

__all__ = [
    "COST_FACT_SCHEMA_VERSION",
    "ComputeRate",
    "CostDimension",
    "CostFact",
    "CostStatus",
    "TokenRate",
    "UnitRate",
    "apply_compute_rate",
    "apply_token_rate",
    "apply_unit_rate",
    "make_fact_id",
    "to_decimal",
]

# Bump only for a BREAKING change to the fact shape. The conformed Athena views
# filter on this, so two versions can coexist while a migration runs.
COST_FACT_SCHEMA_VERSION = "1.0"

# Storage precision. Bedrock per-token rates put a single cheap invocation around
# 1e-6 USD, and a per-1k rate divided by 1000 can add three more places, so
# rounding to cents at write time would floor most individual facts to zero and
# lose the sum. Twelve places holds any realistic per-invocation amount exactly
# while still giving every domain the SAME quantisation — which is what makes
# cross-domain sums add up. Presentation rounding is the reader's job, not ours.
_COST_EXPONENT = Decimal("0.000000000001")

_THOUSAND = Decimal(1000)
_SECONDS_PER_HOUR = Decimal(3600)


class CostDimension(StrEnum):
    """What was consumed. One fact per dimension per unit of work.

    A single ``dimension`` column is what lets one table hold model tokens and
    AgentCore runtime side by side without a schema fork, and lets the conformed
    view sum them per agent.
    """

    MODEL_TOKENS = "model_tokens"
    #: Model consumption that tokens cannot express, one dimension per unit family
    #: because this system resolves exactly one rate per (dimension, region, time).
    #: An image model, a transcription and a video embed are all billed in units a
    #: token count has no way to represent, and folding them into MODEL_TOKENS would
    #: mean multiplying seconds by a per-1k-token rate.
    MODEL_IMAGES = "model_images"
    MODEL_AUDIO = "model_audio"
    MODEL_VIDEO = "model_video"
    MODEL_CHARACTERS = "model_characters"
    MODEL_COMPUTE = "model_compute"
    #: Per produced artifact, for endpoints priced per generation rather than per
    #: image or per second — fal states these as `generations` and `audios`.
    MODEL_OUTPUTS = "model_outputs"
    #: Per-call model billing — rerank is published per 1,000 queries and consumes
    #: no tokens at all.
    MODEL_REQUESTS = "model_requests"
    AGENTCORE_RUNTIME = "agentcore_runtime"
    AGENTCORE_MEMORY_EVENTS = "agentcore_memory_events"
    AGENTCORE_MEMORY_RETRIEVALS = "agentcore_memory_retrievals"
    AGENTCORE_MEMORY_STORAGE = "agentcore_memory_storage"
    #: Long-term memory storage extracted by a "built-in with override" strategy,
    #: which AgentCore prices lower per stored record than a built-in one. A
    #: separate dimension rather than a variant of the row above because this
    #: system resolves exactly one rate per (dimension, region, time) — and
    #: pricing custom-extracted storage at the built-in rate overstates it 3x.
    AGENTCORE_MEMORY_STORAGE_CUSTOM = "agentcore_memory_storage_custom"
    GATEWAY_INVOCATIONS = "gateway_invocations"
    GATEWAY_SEARCH = "gateway_search"
    GATEWAY_TOOL_INDEXING = "gateway_tool_indexing"


class CostStatus(StrEnum):
    """Whether the amount can be trusted.

    ``PRICING_UNAVAILABLE`` records the consumption with no amount. The quantity
    is still true and still worth keeping — a turn that happened must not vanish
    because its rate was missing.
    """

    PRICED = "PRICED"
    PRICING_UNAVAILABLE = "PRICING_UNAVAILABLE"
    RATE_STALE = "RATE_STALE"


def to_decimal(value: Any) -> Decimal:
    """Coerce to ``Decimal`` without ever going through ``float``.

    ``Decimal(0.003)`` is 0.00299999999999999988897769753748..., so rates that
    arrive as JSON numbers are stringified first. Passing floats in is allowed
    for ergonomics but routed through ``repr`` so the shortest exact-round-trip
    representation is used rather than the binary expansion.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):  # bool is an int subclass; almost certainly a bug
        raise TypeError("bool is not a valid numeric cost input")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"not a numeric string: {value!r}") from exc
    raise TypeError(f"cannot convert {type(value).__name__} to Decimal")


def _quantize(amount: Decimal) -> Decimal:
    """Apply the shared storage precision. The ONLY rounding in the pipeline."""
    return amount.quantize(_COST_EXPONENT)


@dataclass(frozen=True, slots=True)
class _RateBase:
    """Provenance carried by every rate, pinned onto the fact as ``rate_ref``.

    Pinning is what stops a later price change from silently rewriting history:
    the fact records which rate produced its amount, so any number can be
    explained after the fact.
    """

    rate_version: str
    effective_from: str
    currency: str = "USD"

    def as_ref(self) -> dict[str, str]:
        return {"rate_version": self.rate_version, "effective_from": self.effective_from}


@dataclass(frozen=True, slots=True)
class TokenRate(_RateBase):
    """Per-1k-token rates (``CostDimension.MODEL_TOKENS``).

    Cache-read and cache-write tokens are their own rates, not a fraction of the
    input rate: Bedrock reports them separately and prices them at roughly 0.1x and
    1.25x. They default to zero so a model without prompt caching needs no change,
    but a cached turn priced with a zero cache rate under-reports rather than
    misreports — the Models domain refuses to price an unpriced unit at all, and
    this is the consumer-side twin of that rate card.
    """

    input_per_1k: Decimal = Decimal(0)
    output_per_1k: Decimal = Decimal(0)
    #: ``None`` means the rate was NOT PUBLISHED, which is different from a rate of
    #: zero. Defaulting an absent cache rate to zero would charge real cached tokens at
    #: nothing and return a partial amount that looks complete, so
    #: :func:`apply_token_rate` refuses that combination instead.
    cache_read_per_1k: Decimal | None = None
    cache_write_per_1k: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_per_1k", to_decimal(self.input_per_1k))
        object.__setattr__(self, "output_per_1k", to_decimal(self.output_per_1k))
        for field_name in ("cache_read_per_1k", "cache_write_per_1k"):
            raw = getattr(self, field_name)
            object.__setattr__(self, field_name, None if raw is None else to_decimal(raw))


@dataclass(frozen=True, slots=True)
class MediaRate(_RateBase):
    """Per-unit model rates for everything tokens cannot express.

    One class for the media dimensions (``MODEL_IMAGES``, ``MODEL_AUDIO``,
    ``MODEL_VIDEO``, ``MODEL_CHARACTERS``, ``MODEL_COMPUTE``, ``MODEL_REQUESTS``)
    because they share a shape — a quantity times a rate — and differ only in which
    component the served rate row carries. The component NAMES are the wire contract
    from ``GET /models/pricing/rates`` and say what the rate is per, so a caller
    cannot multiply a per-second rate by a count of minutes without the mismatch
    being visible at the call site.

    Durations are per SECOND even though vendors quote per minute, matching the
    Models domain's rate card: the conversion happens once, where the rate is
    entered, rather than in every consumer.
    """

    per_image: Decimal = Decimal(0)
    per_megapixel: Decimal = Decimal(0)
    per_step: Decimal = Decimal(0)
    per_second: Decimal = Decimal(0)
    per_output: Decimal = Decimal(0)
    #: Characters and requests are published per thousand.
    per_1k: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        for field_name in (
            "per_image",
            "per_megapixel",
            "per_step",
            "per_second",
            "per_output",
            "per_1k",
        ):
            object.__setattr__(self, field_name, to_decimal(getattr(self, field_name)))


@dataclass(frozen=True, slots=True)
class ComputeRate(_RateBase):
    """Per-hour compute rates (``AGENTCORE_RUNTIME``, browser, code interpreter).

    AgentCore bills vCPU-seconds and GB-seconds; AWS publishes vCPU-hour and
    GB-hour. The conversion lives in ``apply_compute_rate`` so no caller does it.
    """

    per_vcpu_hour: Decimal = Decimal(0)
    per_gb_hour: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "per_vcpu_hour", to_decimal(self.per_vcpu_hour))
        object.__setattr__(self, "per_gb_hour", to_decimal(self.per_gb_hour))


@dataclass(frozen=True, slots=True)
class UnitRate(_RateBase):
    """Per-1000-unit rate (memory events/retrievals/storage, gateway calls)."""

    per_1k: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "per_1k", to_decimal(self.per_1k))


def apply_token_rate(
    input_tokens: int,
    output_tokens: int,
    rate: TokenRate,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal:
    """Sum every token unit at its own rate.

    ``(input/1000 x input_rate) + (output/1000 x output_rate)`` plus the cache-read
    and cache-write tokens, which Bedrock reports separately and prices separately.
    Folding cached tokens into the input count — or dropping them, which is what a
    two-argument formula forces a caller to do — misprices exactly the prompts
    caching was meant to make cheaper.

    Same formula as the Models domain's ``calculateCost``. Division by 1000 is exact
    in base 10, so the only inexactness is the final quantisation.
    """
    _require_non_negative(input_tokens, "input_tokens")
    _require_non_negative(output_tokens, "output_tokens")
    _require_non_negative(cache_read_tokens, "cache_read_tokens")
    _require_non_negative(cache_write_tokens, "cache_write_tokens")

    # Consumed cache tokens with no published rate cannot be priced. Charging them at
    # zero would return an amount that is too small and looks complete; raising lets the
    # caller record the consumption as PRICING_UNAVAILABLE, which is what the Models
    # domain does with UNPRICED_UNIT for exactly this case.
    for tokens, published, name in (
        (cache_read_tokens, rate.cache_read_per_1k, "cache_read_per_1k"),
        (cache_write_tokens, rate.cache_write_per_1k, "cache_write_per_1k"),
    ):
        if tokens and published is None:
            raise ValueError(
                f"{name} is not published, so {tokens} cached tokens cannot be priced; "
                "record the consumption as PRICING_UNAVAILABLE rather than charging zero"
            )

    amount = (
        (Decimal(input_tokens) / _THOUSAND) * rate.input_per_1k
        + (Decimal(output_tokens) / _THOUSAND) * rate.output_per_1k
        + (Decimal(cache_read_tokens) / _THOUSAND) * (rate.cache_read_per_1k or Decimal(0))
        + (Decimal(cache_write_tokens) / _THOUSAND) * (rate.cache_write_per_1k or Decimal(0))
    )
    return _quantize(amount)


def apply_media_rate(
    rate: MediaRate,
    *,
    images: Any = 0,
    megapixels: Any = 0,
    steps: Any = 0,
    seconds: Any = 0,
    outputs: Any = 0,
    per_1k_units: Any = 0,
) -> Decimal:
    """Sum the media units of one invocation at their published rates.

    Every quantity defaults to zero so a caller passes only what it measured, and a
    unit it never consumed contributes nothing. Durations are seconds against a
    per-second rate and per-thousand units (characters, queries) are divided by
    1,000 — the same scales the Models domain's unit table declares, so the two
    sides of the contract cannot disagree about what a rate is per.
    """
    quantities = {
        "images": (to_decimal(images), rate.per_image, Decimal(1)),
        "megapixels": (to_decimal(megapixels), rate.per_megapixel, Decimal(1)),
        "steps": (to_decimal(steps), rate.per_step, Decimal(1)),
        "seconds": (to_decimal(seconds), rate.per_second, Decimal(1)),
        "outputs": (to_decimal(outputs), rate.per_output, Decimal(1)),
        "per_1k_units": (to_decimal(per_1k_units), rate.per_1k, _THOUSAND),
    }
    amount = Decimal(0)
    for name, (quantity, unit_rate, scale) in quantities.items():
        _require_non_negative(quantity, name)
        amount += (quantity / scale) * unit_rate
    return _quantize(amount)


def apply_compute_rate(vcpu_seconds: Any, gb_seconds: Any, rate: ComputeRate) -> Decimal:
    """(vcpu_seconds/3600 x per_vcpu_hour) + (gb_seconds/3600 x per_gb_hour).

    Seconds in, hours out, because that is the shape of what the caller measures
    versus the shape of what AWS publishes.
    """
    vcpu = to_decimal(vcpu_seconds)
    gb = to_decimal(gb_seconds)
    _require_non_negative(vcpu, "vcpu_seconds")
    _require_non_negative(gb, "gb_seconds")
    amount = (vcpu / _SECONDS_PER_HOUR) * rate.per_vcpu_hour + (
        gb / _SECONDS_PER_HOUR
    ) * rate.per_gb_hour
    return _quantize(amount)


def apply_unit_rate(count: int, rate: UnitRate) -> Decimal:
    """count/1000 x per_1k. Memory events, retrievals, gateway invocations."""
    _require_non_negative(count, "count")
    return _quantize((Decimal(count) / _THOUSAND) * rate.per_1k)


def _require_non_negative(value: Any, name: str) -> None:
    number = value if isinstance(value, Decimal) else to_decimal(value)
    if number < 0:
        raise ValueError(f"{name} must be non-negative, got {value!r}")


def make_fact_id(
    *,
    tenant_id: str,
    work_id: str,
    dimension: CostDimension | str,
    unit_id: str = "",
) -> str:
    """Deterministic id for one dimension of one unit of work.

    Two domains recording a fact about the same turn produce the SAME id, so the
    conformed view deduplicates on ``(fact_id, dimension)`` and the union across
    domains is exact. A random uuid per attempt — which is what a naive
    implementation does — makes a retry look like a second charge.

    Args:
        tenant_id: Owning tenant. Part of the hash so ids cannot collide across
            tenants even if a caller reuses work ids.
        work_id: The unit of work — a session id, an execution id, a job id.
        dimension: What was consumed. One fact per dimension per unit of work.
        unit_id: Sub-unit within the work, e.g. a turn number or step name.
            Omit for work that bills once.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for a deterministic fact_id")
    if not work_id:
        raise ValueError("work_id is required for a deterministic fact_id")
    dim = dimension.value if isinstance(dimension, CostDimension) else str(dimension)
    # Length-prefixed so ("a", "bc") and ("ab", "c") cannot hash alike.
    canonical = "\x1f".join((tenant_id, work_id, unit_id, dim))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


# Quantity shapes each dimension accepts, as ALTERNATIVES: a fact satisfies a
# dimension when at least one shape is fully present. Validated so a domain cannot
# invent a shape the conformed view has no column for.
#
# Alternatives exist because one dimension can be billed in more than one unit. An
# image endpoint is priced per image, per megapixel (fal FLUX) or per diffusion step
# (Fireworks SDXL), and a fact reports the unit that was actually billed — requiring
# `images` from a per-megapixel endpoint would reject the true quantity.
_REQUIRED_QUANTITY: dict[CostDimension, tuple[frozenset[str], ...]] = {
    CostDimension.MODEL_TOKENS: (frozenset({"input_tokens", "output_tokens"}),),
    # Media dimensions carry the quantity their rate is per. `seconds` covers both
    # audio and video because the dimension already says which one — a single
    # `duration_seconds` key on a shared dimension is what makes a transcription and
    # a video render indistinguishable in the conformed view.
    # Any ONE of the three image-family quantities: an endpoint priced per megapixel or
    # per step reports that, not an image count, and requiring `images` would reject the
    # fact whose unit is actually billed.
    CostDimension.MODEL_IMAGES: (
        frozenset({"images"}),
        frozenset({"megapixels"}),
        frozenset({"steps"}),
    ),
    CostDimension.MODEL_AUDIO: (frozenset({"seconds"}),),
    CostDimension.MODEL_VIDEO: (frozenset({"seconds"}),),
    CostDimension.MODEL_CHARACTERS: (frozenset({"per_1k_units"}),),
    CostDimension.MODEL_COMPUTE: (frozenset({"seconds"}),),
    CostDimension.MODEL_OUTPUTS: (frozenset({"outputs"}),),
    CostDimension.MODEL_REQUESTS: (frozenset({"per_1k_units"}),),
    CostDimension.AGENTCORE_RUNTIME: (frozenset({"vcpu_seconds", "gb_seconds"}),),
    CostDimension.AGENTCORE_MEMORY_EVENTS: (frozenset({"count"}),),
    CostDimension.AGENTCORE_MEMORY_RETRIEVALS: (frozenset({"count"}),),
    CostDimension.AGENTCORE_MEMORY_STORAGE: (frozenset({"count"}),),
    CostDimension.AGENTCORE_MEMORY_STORAGE_CUSTOM: (frozenset({"count"}),),
    CostDimension.GATEWAY_INVOCATIONS: (frozenset({"count"}),),
    CostDimension.GATEWAY_SEARCH: (frozenset({"count"}),),
    CostDimension.GATEWAY_TOOL_INDEXING: (frozenset({"count"}),),
}

# Caller-context keys the conformed views project. Unknown keys are rejected so a
# typo silently attributing spend to nothing is caught at write time.
_CALLER_CONTEXT_KEYS = frozenset(
    {
        "agent_id",
        "agent_version",
        "session_id",
        "turn_id",
        # The invocation this spend belongs to. The record already carries
        # cost_fact_ids (run -> facts); this is the reverse edge (fact -> run), so
        # "what did THIS run cost" is answerable from the fact side alone —
        # including from the cold tier, where the record does not exist.
        "invocation_id",
        "pipeline_id",
        "node_id",
        "execution_id",
        "prompt_id",
        "runtime_arn",
    }
)


@dataclass(frozen=True, slots=True)
class CostFact:
    """One dimension of consumption by one caller, priced or explicitly not.

    Construct through :meth:`priced` or :meth:`unpriced` rather than directly —
    they enforce the status/amount pairing that downstream sums depend on.
    """

    tenant_id: str
    fact_id: str
    occurred_at: str
    dimension: CostDimension
    source_service: str
    provider: str
    resource_id: str
    region: str
    quantity: dict[str, Any]
    status: CostStatus
    amount: Decimal | None
    currency: str
    caller_context: dict[str, str] = field(default_factory=dict)
    rate_ref: dict[str, str] | None = None
    schema_version: str = COST_FACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.tenant_id:
            raise ValueError("tenant_id is required — a fact with no tenant cannot be billed")
        if not self.source_service:
            raise ValueError("source_service is required — an unattributed fact is not useful")
        alternatives = _REQUIRED_QUANTITY[self.dimension]
        present = set(self.quantity)
        if not any(shape <= present for shape in alternatives):
            shapes = " or ".join(str(sorted(shape)) for shape in alternatives)
            raise ValueError(f"{self.dimension} requires quantity keys {shapes}")
        unknown = set(self.caller_context) - _CALLER_CONTEXT_KEYS
        if unknown:
            raise ValueError(f"unknown caller_context keys {sorted(unknown)}")
        if self.status is CostStatus.PRICED:
            if self.amount is None:
                raise ValueError("PRICED fact must carry an amount")
            if self.rate_ref is None:
                raise ValueError("PRICED fact must pin the rate that produced it")
        elif self.amount is not None:
            raise ValueError(f"{self.status} fact must not carry an amount")

    @classmethod
    def priced(
        cls,
        *,
        tenant_id: str,
        dimension: CostDimension,
        source_service: str,
        provider: str,
        resource_id: str,
        region: str,
        quantity: dict[str, Any],
        amount: Decimal,
        rate: _RateBase,
        caller_context: dict[str, str] | None = None,
        work_id: str = "",
        unit_id: str = "",
        fact_id: str = "",
        occurred_at: str = "",
    ) -> CostFact:
        """A fact with a trustworthy amount and the rate that produced it."""
        return cls(
            tenant_id=tenant_id,
            fact_id=fact_id
            or make_fact_id(
                tenant_id=tenant_id,
                work_id=work_id or _work_id_from_context(caller_context or {}),
                dimension=dimension,
                unit_id=unit_id or (caller_context or {}).get("turn_id", ""),
            ),
            occurred_at=occurred_at or _utc_now(),
            dimension=dimension,
            source_service=source_service,
            provider=provider,
            resource_id=resource_id,
            region=region,
            quantity=dict(quantity),
            status=CostStatus.PRICED,
            amount=_quantize(to_decimal(amount)),
            currency=rate.currency,
            caller_context=dict(caller_context or {}),
            rate_ref=rate.as_ref(),
        )

    @classmethod
    def unpriced(
        cls,
        *,
        tenant_id: str,
        dimension: CostDimension,
        source_service: str,
        provider: str,
        resource_id: str,
        region: str,
        quantity: dict[str, Any],
        status: CostStatus = CostStatus.PRICING_UNAVAILABLE,
        currency: str = "USD",
        caller_context: dict[str, str] | None = None,
        work_id: str = "",
        unit_id: str = "",
        fact_id: str = "",
        occurred_at: str = "",
    ) -> CostFact:
        """Consumption that happened but could not be priced.

        Recorded rather than dropped: the quantity is still true, and a turn that
        happened must not disappear because a rate was missing. Downstream can
        then report "N invocations, cost unknown" instead of implying they were
        free.
        """
        if status is CostStatus.PRICED:
            raise ValueError("use CostFact.priced() for a priced fact")
        return cls(
            tenant_id=tenant_id,
            fact_id=fact_id
            or make_fact_id(
                tenant_id=tenant_id,
                work_id=work_id or _work_id_from_context(caller_context or {}),
                dimension=dimension,
                unit_id=unit_id or (caller_context or {}).get("turn_id", ""),
            ),
            occurred_at=occurred_at or _utc_now(),
            dimension=dimension,
            source_service=source_service,
            provider=provider,
            resource_id=resource_id,
            region=region,
            quantity=dict(quantity),
            status=status,
            amount=None,
            currency=currency,
            caller_context=dict(caller_context or {}),
            rate_ref=None,
        )

    def to_item(self) -> dict[str, Any]:
        """DynamoDB-ready mapping. ``Decimal`` is preserved; no floats appear."""
        return {
            "tenant_id": self.tenant_id,
            "fact_id": self.fact_id,
            "occurred_at": self.occurred_at,
            "schema_version": self.schema_version,
            "dimension": str(self.dimension),
            "source_service": self.source_service,
            "caller_context": dict(self.caller_context),
            "provider": self.provider,
            "resource_id": self.resource_id,
            "region": self.region,
            "quantity": dict(self.quantity),
            "rate_ref": dict(self.rate_ref) if self.rate_ref else None,
            "cost": {
                "amount": self.amount,
                "currency": self.currency,
                "status": str(self.status),
            },
        }

    def to_event_detail(self) -> dict[str, Any]:
        """JSON-serialisable mapping for EventBridge (``Decimal`` -> ``str``).

        Cost crosses the wire as a STRING, not a float. ``json.dumps`` on a float
        is where precision quietly dies, and a consumer that reads it back as a
        float inherits the error.
        """
        item = self.to_item()
        amount = item["cost"]["amount"]
        item["cost"]["amount"] = str(amount) if amount is not None else None
        return item


def _work_id_from_context(caller_context: dict[str, str]) -> str:
    """Best available unit-of-work id, in order of specificity.

    Only genuinely per-execution identifiers qualify. ``agent_id``,
    ``pipeline_id`` and ``node_id`` are deliberately NOT candidates: they
    identify long-lived entities, so using one as the work id would collapse
    every turn for that entity onto a single ``fact_id`` and deduplicate away all
    but one turn's spend. Raising is correct — a caller that cannot say which
    unit of work it is billing has nothing meaningful to record.
    """
    for key in ("session_id", "execution_id"):
        value = caller_context.get(key)
        if value:
            return value
    raise ValueError(
        "cannot derive work_id: pass work_id= explicitly, or include a "
        "session_id / execution_id in caller_context"
    )


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
