"""Publish a health band as a CloudWatch metric, so non-metric signals reach the timeline.

**The gap this closes.** The band timeline is reconstructed by replaying
:func:`shared_utilities.health.compute_health` over historical CloudWatch buckets.
That works for anything CloudWatch already measures — Lambda errors,
throttles, duration, queue depth and age. It does not work for a signal that only
exists when something asks: an OpenSearch cluster colour, a Neptune graph that
answers or does not, a satellite region in another account, a credential that has
expired. Those services could be entirely down and the timeline would show their
domains as ``unknown``-because-quiet, indistinguishable from a domain nobody
happened to call.

So the rule is the one the plan states: if a health signal is not a published
metric, publish it as one. This module is the single way to do that.

**Why the value is the band's rank, not a boolean or a string.** CloudWatch
aggregates numbers, and the canonical ranks are a unique total order
(``healthy 0 < unknown 1 < degraded 2 < error 3``). That makes ``Maximum`` over a
period exactly worst-band-wins — the same rule the rollup uses — for free, and it
survives being aggregated twice: max over a period, then max across signals, then
max across the domain, all give the same answer as scoring once. A boolean could
not express ``unknown``, and a string could not be aggregated at all.

**Why raw EMF rather than the Powertools ``Metrics`` object.** Two reasons, both
practical. The namespace has to be pinned: Powertools takes its namespace from
``POWERTOOLS_METRICS_NAMESPACE``, and the composer's ``SEARCH`` expression has to
name a namespace literally, so a per-function environment variable would make the
read path depend on every writer's configuration. And a second ``Metrics``
instance inside a handler that already has one competes over flush timing and
emits "no application metrics to publish" warnings on the paths that do not gauge
anything. A single ``print`` of an EMF document has neither problem.

**No tenant dimension, deliberately.** ``observability.emit_business_metric``
stamps ``TenantId``, which is right for business metrics and wrong here: it would
fragment one platform gauge into one series per tenant, and the ``SEARCH``
expression the composer uses would then return a series per tenant per signal.
Platform health is not a per-tenant fact — a red OpenSearch cluster is red for
everyone.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

from shared_utilities.health import BAND_RANK, HealthBand, resolve_band

__all__ = [
    "HEALTH_GAUGE_DIMENSIONS",
    "HEALTH_GAUGE_METRIC",
    "HEALTH_GAUGE_NAMESPACE",
    "SIGNAL_OVERALL",
    "emit_health_gauge",
    "emit_health_gauges",
]

#: Pinned namespace. Must match the composer's ``SEARCH`` expression exactly, so it
#: lives here as a constant rather than in an environment variable — see the module
#: docstring.
HEALTH_GAUGE_NAMESPACE = "MediaLake/Health"

#: The gauge's metric name. The value is the band's rank, not a count.
HEALTH_GAUGE_METRIC = "HealthBandRank"

#: Dimension names. ``Domain`` is what the composer searches on; ``Signal`` keeps
#: the individual dependency identifiable so a per-domain view can say *which*
#: dependency was red, not merely that one was.
HEALTH_GAUGE_DIMENSIONS = ("Domain", "Signal")

#: Signal name for a domain's rolled-up band. Emitted alongside the per-dependency
#: gauges; the redundancy is harmless because ``Maximum`` is idempotent, and it
#: means a domain with no dependency checks at all still records a band.
SIGNAL_OVERALL = "overall"


def _emit(document: dict[str, Any]) -> None:
    """Write one EMF document to stdout.

    Split out so tests can capture it without patching ``print`` globally, and so
    the flush is explicit — an unflushed buffer at the end of a Lambda invocation is
    how a metric silently goes missing.
    """
    sys.stdout.write(json.dumps(document, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def emit_health_gauge(
    domain: str,
    signal: str,
    band: Any,
    *,
    timestamp_ms: int | None = None,
) -> HealthBand:
    """Publish one ``(domain, signal)`` band as a CloudWatch gauge.

    Args:
        domain: The domain the signal belongs to. Must match the domain names in
            ``OBSERVABILITY_DOMAINS`` or the composer will not find the series.
        signal: What was measured — a dependency id such as ``opensearch``, or
            :data:`SIGNAL_OVERALL` for the domain's rolled-up band.
        band: Anything :func:`~shared_utilities.health.resolve_band` accepts. An
            unrecognised value becomes ``unknown``, never ``healthy``, so a caller
            passing something odd cannot publish a false green.
        timestamp_ms: Override the EMF timestamp. Only for tests; CloudWatch
            rejects timestamps more than two weeks old or two hours in the future.

    Returns:
        The band that was actually published, after resolution.
    """
    resolved = resolve_band(band)
    _emit(
        {
            "_aws": {
                "Timestamp": timestamp_ms if timestamp_ms is not None else int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": HEALTH_GAUGE_NAMESPACE,
                        "Dimensions": [list(HEALTH_GAUGE_DIMENSIONS)],
                        "Metrics": [{"Name": HEALTH_GAUGE_METRIC, "Unit": "None"}],
                    }
                ],
            },
            "Domain": domain,
            "Signal": signal,
            HEALTH_GAUGE_METRIC: BAND_RANK[resolved],
            # Carried as a log field, not a dimension: the word is what makes the
            # log line readable, but adding it as a dimension would double the
            # series count and let one signal appear under two dimension sets when
            # its band changed.
            "band": resolved.value,
        }
    )
    return resolved


def emit_health_gauges(
    domain: str,
    bands_by_signal: dict[str, Any],
    *,
    overall: Any = None,
    timestamp_ms: int | None = None,
) -> HealthBand:
    """Publish a domain's per-signal bands plus its rollup, in one call.

    ``overall`` defaults to the worst of ``bands_by_signal``, which is the rollup
    rule. Pass it explicitly only when the domain's own band is not simply the worst
    of the signals given here.

    An empty ``bands_by_signal`` still publishes an ``overall`` of ``unknown``: a
    domain that declared no signals has told us nothing, and emitting nothing at all
    would be indistinguishable from the domain not running.
    """
    resolved: list[HealthBand] = []
    for signal, band in bands_by_signal.items():
        resolved.append(emit_health_gauge(domain, signal, band, timestamp_ms=timestamp_ms))

    if overall is not None:
        rollup = resolve_band(overall)
    elif resolved:
        rollup = max(resolved, key=lambda band: BAND_RANK[band])
    else:
        rollup = HealthBand.UNKNOWN

    emit_health_gauge(domain, SIGNAL_OVERALL, rollup, timestamp_ms=timestamp_ms)
    return rollup
