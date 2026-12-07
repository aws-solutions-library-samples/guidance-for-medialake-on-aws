"""Trigger worker: metadata-trigger value reads (events carry no values).

The worker reads the namespace at the event's version and attaches the watched values
to the observation. These pin the three outcomes of that read:

* read version == event version → attached (and ``where`` evaluated);
* read version  > event version → the event is superseded; dropped (a newer alias-move
  event is on its way and is the one to act on);
* read version  < event version, no production yet, or the read failed → the read model
  lags: ``MetadataValuePending`` (an ``ExecutionThrottled``), i.e. re-queue, never ack.
"""

from __future__ import annotations

import pytest
from domain.trigger_conditions import Observation, TriggerSpec, metadata_trigger_config

from pipelines.workers.trigger import handler as h

NS = "blk-routing"
SPEC = TriggerSpec.from_config(
    "n_trigger",
    metadata_trigger_config(
        {
            "namespace": NS,
            "where": [{"field": "editorialDomain", "op": "in", "values": ["news"]}],
            "watchFields": ["editorialDomain", "programForm"],
        }
    ),
)
VALUE = {"editorialDomain": "news", "programForm": "news_form", "routingEvidence": "s3://x"}


def _attach(version: int):
    obs = [("metadata", Observation(id=NS, version=version))]
    return h._attach_metadata_values(SPEC, obs, tenant_id="t-1", pipeline_id="p", asset_id="a1")


def test_attaches_values_at_the_event_version(monkeypatch) -> None:
    monkeypatch.setattr(h, "_read_namespace_value", lambda t, a, n: (4, VALUE))
    ((cid, obs),) = _attach(4)
    assert cid == "metadata" and obs.version == 4 and obs.matched is True
    assert obs.values == {"editorialDomain": "news", "programForm": "news_form"}


def test_predicate_is_evaluated_on_the_read_value(monkeypatch) -> None:
    monkeypatch.setattr(
        h, "_read_namespace_value", lambda t, a, n: (4, dict(VALUE, editorialDomain="factual"))
    )
    ((_, obs),) = _attach(4)
    assert obs.matched is False


def test_superseded_event_is_dropped(monkeypatch) -> None:
    monkeypatch.setattr(h, "_read_namespace_value", lambda t, a, n: (6, VALUE))
    assert _attach(4) == []


@pytest.mark.parametrize("read", [(3, VALUE), (None, {})])
def test_lagging_read_requeues(monkeypatch, read) -> None:
    monkeypatch.setattr(h, "_read_namespace_value", lambda t, a, n: read)
    with pytest.raises(h.MetadataValuePending) as info:
        _attach(4)
    assert isinstance(info.value, h.ExecutionThrottled)  # the re-queue path, never ack


def test_failed_read_requeues(monkeypatch) -> None:
    def boom(*_a):
        raise RuntimeError("GET returned 503")

    monkeypatch.setattr(h, "_read_namespace_value", boom)
    with pytest.raises(h.MetadataValuePending, match="503"):
        _attach(4)
