"""The scheduled hydration reconciliation sweep — EXECUTED, not scanned.

A review found the sweep had no behavioural coverage at all: its
only tests were three synth-template assertions plus a substring scan of its own
source, and pointing ``event.get("entries")`` at a key the EventBridge rule never
sends left the infra suite green at 25/25. A remediation mechanism asserted by
``"_reconcile" in source`` is satisfied by the word appearing in a comment.

So these rows invoke ``sweep.handler`` and assert what it *did*:

1. the entries in the rule's input reach the reconcile loop, by value;
2. the teardown retry re-reconciles only what is still pending;
3. the failure count that feeds the alarm is the real length;
4. **an empty input reports a FAILURE, not health** — the inversion that once hid a broken rule.

``sweep.py`` does ``from handler import …``, so its directory has to be on
``sys.path`` under the bare name ``handler``. Other custom-resource test modules
sys.path-import their own ``handler``, so this file loads the pair under unique
module names and restores ``sys.modules`` afterwards — whichever file imported
first would otherwise shadow the other.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_CR_DIR = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "instantiate_default_pipelines"
)


def _load_sweep():
    """Load ``sweep`` with its sibling ``handler`` importable as ``handler``.

    The sweep's whole design point is that it shares the deploy-time asset rather
    than carrying a second copy of the hydration client, so the import it performs
    is part of what is under test — loading it with a stubbed ``handler`` would
    test a different module than the one that ships.
    """
    saved = {name: sys.modules.get(name) for name in ("handler", "sweep")}
    sys.path.insert(0, str(_CR_DIR))
    try:
        for name in ("handler", "sweep"):
            spec = importlib.util.spec_from_file_location(name, _CR_DIR / f"{name}.py")
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        return sys.modules["sweep"]
    finally:
        if str(_CR_DIR) in sys.path:
            sys.path.remove(str(_CR_DIR))
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


@pytest.fixture
def sweep(monkeypatch: pytest.MonkeyPatch):
    """The sweep module, with the network and the clock removed.

    ``emit_failure_count`` and ``_reconcile`` are replaced per test; ``time.sleep``
    is neutralised so the teardown-retry row does not pay 3 × the real wait.
    """
    module = _load_sweep()
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


def _entry(entry_id: str, tenant: str = "default") -> dict[str, Any]:
    return {
        "tenant_id": tenant,
        "plane": "resource",
        "entry_id": entry_id,
        "version": "1.0.0",
        "variables": {},
    }


class TestTheRuleInputReachesTheReconcileLoop:
    """The mutation target is the consumer, not the synthed producer.

    ``test_the_entries_ride_the_rule_input`` in the stack suite asserts
    ``payload["entries"]`` on the CloudFormation template — which pins what the rule
    SENDS and says nothing about what the handler READS. These two rows fail if the
    key, the ordering or the pass-through changes.
    """

    def test_the_entries_are_handed_to_reconcile_by_value(self, sweep, monkeypatch):
        seen: list[list[dict]] = []

        def _fake_reconcile(entries):
            seen.append(list(entries))
            return [], []

        counts: list[int] = []
        monkeypatch.setattr(sweep, "_reconcile", _fake_reconcile)
        monkeypatch.setattr(sweep, "emit_failure_count", counts.append)

        entries = [_entry("person-entity-view"), _entry("location-entity-view")]
        result = sweep.handler({"entries": entries}, None)

        assert seen == [entries], seen
        assert result == {"reconciled": 2, "failures": []}
        assert counts == [0]

    def test_a_wrong_payload_key_is_not_silently_an_empty_sweep(self, sweep, monkeypatch):
        """Renaming the payload key (``entries`` -> ``entryList``) has to be visible.

        With the empty branch now reporting a failure, reading the wrong key stops
        being indistinguishable from a clean run — it reports 1.
        """
        called: list[Any] = []
        counts: list[int] = []

        def _record(entries):
            called.append(list(entries))
            return [], []

        monkeypatch.setattr(sweep, "_reconcile", _record)
        monkeypatch.setattr(sweep, "emit_failure_count", counts.append)

        result = sweep.handler({"entryList": [_entry("person-entity-view")]}, None)

        assert called == []
        assert counts == [1]
        assert result["failures"] == ["sweep invoked with no entries"]


class TestTheEmptyInputReportsAFailureNotHealth:
    """Reporting health on an empty input, stated as its own class because it was the defect.

    The entry list is generated at synth from ``hydration_entries``, so an empty one
    does not mean "this deployment hydrates nothing" — it means the rule was
    synthesised wrong or the payload shape drifted. Publishing ``0`` (the healthy
    value) made the alarm read clean forever in exactly the case the sweep exists to
    catch. The deploy-time handler raises on the identical condition.
    """

    @pytest.mark.parametrize("event", [{}, {"entries": []}, {"entries": None}])
    def test_every_empty_shape_meters_one_failure(self, sweep, monkeypatch, event):
        counts: list[int] = []
        monkeypatch.setattr(sweep, "emit_failure_count", counts.append)
        monkeypatch.setattr(
            sweep, "_reconcile", lambda _entries: pytest.fail("reconcile must not run")
        )

        result = sweep.handler(event, None)

        assert counts == [1], "an empty sweep must not publish the healthy value"
        assert result == {"reconciled": 0, "failures": ["sweep invoked with no entries"]}

    def test_it_reports_rather_than_raises(self, sweep, monkeypatch):
        """A scheduled Lambda that throws is retried by nobody in a way that helps;
        the alarm is the channel that reaches a human. So this must RETURN."""
        monkeypatch.setattr(sweep, "emit_failure_count", lambda _count: None)
        assert sweep.handler({"entries": []}, None)["reconciled"] == 0


class TestTheTeardownRetry:
    def test_only_the_still_pending_entries_are_re_reconciled(self, sweep, monkeypatch):
        """The supersede deletes are issued in the first pass and tear down in
        parallel, so the retry covers what is still holding its name — not the whole
        list again, which would re-import the entries that already landed."""
        calls: list[list[dict]] = []
        pending = _entry("location-entity-view")

        def _fake_reconcile(entries):
            calls.append(list(entries))
            return ([], [pending]) if len(calls) == 1 else ([], [])

        monkeypatch.setattr(sweep, "_reconcile", _fake_reconcile)
        monkeypatch.setattr(sweep, "emit_failure_count", lambda _count: None)

        entries = [_entry("person-entity-view"), pending]
        sweep.handler({"entries": entries}, None)

        assert calls == [entries, [pending]], calls

    def test_an_entry_that_never_tears_down_becomes_a_named_failure(self, sweep, monkeypatch):
        stuck = _entry("location-entity-view")
        counts: list[int] = []
        monkeypatch.setattr(sweep, "_reconcile", lambda entries: ([], list(entries)))
        monkeypatch.setattr(sweep, "emit_failure_count", counts.append)

        result = sweep.handler({"entries": [stuck]}, None)

        assert counts == [1]
        assert len(result["failures"]) == 1
        # The failure NAMES the entry, per the AC's "failures name the seam".
        assert "location-entity-view" in result["failures"][0]
        assert "teardown" in result["failures"][0] or "holds its name" in result["failures"][0]


class TestTheFailureCountFeedingTheAlarm:
    def test_the_metered_count_is_the_real_failure_count(self, sweep, monkeypatch):
        counts: list[int] = []
        monkeypatch.setattr(sweep, "_reconcile", lambda _entries: (["a: boom", "b: boom"], []))
        monkeypatch.setattr(sweep, "emit_failure_count", counts.append)

        result = sweep.handler({"entries": [_entry("a"), _entry("b")]}, None)

        assert counts == [2]
        assert result["failures"] == ["a: boom", "b: boom"]

    def test_a_clean_sweep_publishes_zero_rather_than_nothing(self, sweep, monkeypatch):
        """Zero on success is what makes ``TreatMissingData.BREACHING`` mean what it
        says — a metric that only appears on failure forces the missing-data policy
        to be wrong half the time. The alarm's own reasoning depends on this."""
        counts: list[int] = []
        monkeypatch.setattr(sweep, "_reconcile", lambda _entries: ([], []))
        monkeypatch.setattr(sweep, "emit_failure_count", counts.append)

        sweep.handler({"entries": [_entry("person-entity-view")]}, None)

        assert counts == [0]


class TestItBorrowsTheInstallerAuthorityRatherThanBuildingIt:
    def test_the_sweep_constructs_no_identity_of_its_own(self, sweep):
        """``hydration.py`` is the only module allowed to construct the system
        installer actor, and everything else borrows that authority by calling
        ``POST /templates/hydrate``. A source scan is the right shape for "this
        spelling appears nowhere" — the behavioural half is that the sweep reuses the
        deploy's own reconcile loop, which the rows above assert.
        """
        source = (_CR_DIR / "sweep.py").read_text(encoding="utf-8")
        assert "system_installer" not in source
        assert "boto3" not in source
        # It imports the deploy-time loop rather than re-implementing it.
        assert "from handler import" in source
        assert sweep._reconcile.__module__ == "handler"
