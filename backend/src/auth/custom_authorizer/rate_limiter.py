"""Cross-invocation rate limiting for the custom authorizer.

``BaseAuthStrategy._validate_rate_limit`` was a documented no-op: every strategy
called it, and it returned unconditionally. The configured per-key
``rateLimit`` on an API-key record, and the 100/min and 1000/min figures in the
JWT and IAM strategies, therefore enforced nothing at all.

An in-process counter cannot fix that. Lambda gives each concurrent container its
own memory and discards it on scale-in, so a per-container counter is reset by the
very traffic burst it exists to limit. Shared state is the only thing that works
here, so the counter lives in DynamoDB.

**Fixed window, not sliding.** Each ordinary limit uses one item and high-volume
limits are divided into exact quotas over several partition-key shards. Every item
is incremented with an atomic conditional ``ADD``. The aggregate quotas sum to the
configured limit, while sharding keeps the 500,000/min service ceiling away from a
single DynamoDB hot key. A request probes only a bounded number of shards, so its
cost never scales with the limit. A fixed window can admit up to 2x the limit
across a window boundary — ``limit`` requests at the end of one window and
``limit`` more at the start of the next. A sliding window would need per-request
timestamps and a range read on every request, a large hot-path cost increase.

**Fails OPEN.** If DynamoDB is unavailable the request is allowed and the failure
is logged at ``error``. This is deliberate and is the opposite of the rest of this
authorizer, which fails closed: a limiter outage that denied every request would
convert a metering dependency into a total platform outage. Rate limiting protects
capacity, it is not an authorization decision — the caller has already
authenticated and had its permissions checked by the time this runs.

Items self-expire via a DynamoDB TTL attribute, so no sweeper is needed.

**Off by default, switchable per environment.** ``api.rate_limiting_enabled`` in
the deployment config wires :data:`ENABLED_ENV`. While off, ``check`` returns
immediately and the authorizer is not even granted write access to the counter
table. Metering is a capacity backstop against runaway callers rather than part
of the security boundary, so it is opted into per environment once expected
traffic is understood. Nothing else depends on it: authentication, route
capabilities, API-key IP allowlists and API-key resource scopes apply either way.
"""

from __future__ import annotations

import math
import os
import secrets
import time

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

#: Table holding the window counters. Set by the CDK; when absent, limiting is
#: disabled (and says so once) rather than failing the request.
TABLE_NAME_ENV = "RATE_LIMIT_TABLE_NAME"

#: Per-environment metering switch, wired from ``api.rate_limiting_enabled``.
#:
#: Absent means DISABLED, matching the configuration default so there is exactly
#: one default across config, CDK and runtime rather than two that can disagree.
#: The CDK always sets this variable explicitly — to ``"true"`` or ``"false"`` —
#: so an absent value never occurs in a deployed environment; a template test
#: pins that. Only an explicit truthy value turns metering on.
ENABLED_ENV = "RATE_LIMITING_ENABLED"

_table = None
_warned_unconfigured = False
_logged_disabled = False


def _limiting_enabled() -> bool:
    """Whether this environment meters requests at all."""
    return os.environ.get(ENABLED_ENV, "false").strip().lower() in ("true", "1", "yes")


#: Window length. 60s matches how every caller expresses its limit
#: (``requestsPerMinute``).
WINDOW_SECONDS = 60

#: How long an item outlives its window before TTL reclaims it. Two windows, so a
#: clock skew between writers cannot expire a counter that is still in use.
_TTL_SLACK_SECONDS = WINDOW_SECONDS * 2

#: Keep each counter below ~500 writes/second. DynamoDB partition ceilings are
#: workload-dependent; targeting 30k/min leaves headroom below the commonly cited
#: ~1k writes/second hot-partition limit instead of treating it as a design point.
_TARGET_REQUESTS_PER_SHARD_PER_MINUTE = 30_000

#: How many shards one request may try before it gives up and denies.
#:
#: Probing every shard would make the limit exactly saturating, but a caller that
#: is over its limit would then pay one conditional write per shard per request
#: (17 for the 500,000/min service ceiling) — a cost and latency amplification
#: driven by the misbehaving caller. Capping the probe trades a sliver of
#: utilization for bounded work: at most this many writes and round trips per
#: request, whatever the limit.
#:
#: It only ever costs admissions, never grants them. Each shard keeps its exact
#: quota, so the total admitted stays ≤ the configured limit no matter how few
#: shards a request tries; the ceiling is unchanged. What can happen is denying
#: marginally early, and only once nearly every shard is already full: the start
#: shard is uniformly random per request, so fill is even by construction rather
#: than by luck of the traffic pattern.
_MAX_SHARD_PROBES = 3


def _get_table():
    """Lazily construct the table resource (reused across invocations)."""
    global _table
    if _table is None:
        name = os.environ.get(TABLE_NAME_ENV, "")
        if not name:
            return None
        _table = boto3.resource("dynamodb").Table(name)
    return _table


def _window_id(now: float) -> int:
    return int(now // WINDOW_SECONDS)


def _shard_count(requests_per_minute: int) -> int:
    """Number of partition keys needed to enforce this volume safely."""
    return max(
        1,
        math.ceil(requests_per_minute / _TARGET_REQUESTS_PER_SHARD_PER_MINUTE),
    )


def _shard_limit(requests_per_minute: int, shard_count: int, shard: int) -> int:
    """Allocate an exact portion of the total limit to one shard.

    The per-shard quotas sum to exactly ``requests_per_minute``; sharding must not
    accidentally increase the caller's authority by rounding every shard up.
    """
    base, remainder = divmod(requests_per_minute, shard_count)
    return base + (1 if shard < remainder else 0)


def _shard_order(shard_count: int) -> list[int]:
    """Shards this request may try, in order — a random-offset contiguous run.

    Capped at :data:`_MAX_SHARD_PROBES` so per-request work does not grow with the
    limit. The random offset is what keeps fill even across shards.
    """
    start = secrets.randbelow(shard_count) if shard_count > 1 else 0
    probes = min(shard_count, _MAX_SHARD_PROBES)
    return [(start + offset) % shard_count for offset in range(probes)]


def check(principal_id: str, requests_per_minute: int) -> tuple[bool, int]:
    """Count this request and report whether the principal is within its limit.

    High limits are spread over multiple DynamoDB partition keys. Each shard uses
    a conditional atomic ``ADD`` against its own exact quota, and the quotas sum to
    the configured limit — so no more than that many requests can succeed in a
    window while the table is available. This makes the 500,000/min IAM limit a
    real ceiling without one hot partition key.

    A request tries at most :data:`_MAX_SHARD_PROBES` shards, so its cost and
    latency are bounded regardless of the limit. That can deny marginally early
    when nearly every shard is already full; it can never admit beyond the limit.

    Returns ``(True, count)`` on success, where ``count`` is the selected shard's
    current counter value; ``(False, limit + 1)`` when every probed shard is full;
    and ``(True, 0)`` on an infrastructure fault (the documented
    availability-preserving fail-open policy).
    """
    if not _limiting_enabled():
        global _logged_disabled
        if not _logged_disabled:
            logger.info(
                "Request metering is disabled for this environment (%s=false) — "
                "authentication, capabilities, IP allowlists and resource scopes "
                "are unaffected",
                ENABLED_ENV,
            )
            _logged_disabled = True
        return True, 0

    if requests_per_minute <= 0:
        logger.warning(
            "Non-positive rate limit treated as unlimited",
            extra={"principal_id": principal_id, "limit": requests_per_minute},
        )
        return True, 0

    table = _get_table()
    if table is None:
        global _warned_unconfigured
        if not _warned_unconfigured:
            logger.warning("%s not configured — rate limiting is DISABLED", TABLE_NAME_ENV)
            _warned_unconfigured = True
        return True, 0

    now = time.time()
    window = _window_id(now)
    shard_count = _shard_count(requests_per_minute)

    for shard in _shard_order(shard_count):
        quota = _shard_limit(requests_per_minute, shard_count, shard)
        pk = f"RATE#{principal_id}#{window}#S{shard}"
        try:
            response = table.update_item(
                Key={"PK": pk, "SK": "COUNTER"},
                # The condition stops writes once a shard reaches its allocation;
                # over-limit traffic therefore cannot keep heating the partition.
                UpdateExpression="ADD #c :one SET #ttl = if_not_exists(#ttl, :ttl)",
                ConditionExpression="attribute_not_exists(#c) OR #c < :quota",
                ExpressionAttributeNames={"#c": "count", "#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":one": 1,
                    ":quota": quota,
                    ":ttl": int(now) + _TTL_SLACK_SECONDS,
                },
                ReturnValues="UPDATED_NEW",
            )
            return True, int(response["Attributes"]["count"])
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            logger.error(
                "Rate-limit check failed — allowing the request (fail-open)",
                extra={"principal_id": principal_id, "error": str(e)},
            )
            return True, 0
        except Exception as e:  # noqa: BLE001 — availability-preserving fail OPEN
            logger.error(
                "Rate-limit check failed — allowing the request (fail-open)",
                extra={"principal_id": principal_id, "error": str(e)},
            )
            return True, 0

    return False, requests_per_minute + 1


def reset_for_tests() -> None:
    """Drop the cached table handle and the one-shot log flags."""
    global _table, _warned_unconfigured, _logged_disabled
    _table = None
    _warned_unconfigured = False
    _logged_disabled = False
