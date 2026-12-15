"""Guardrail: backend code publishes domain events through ``shared_utilities.events``.

Audit's rules, and every other consumer that moved to EventsV2, listen on the EventsV2
bus. A worker that calls an EventBridge client's ``put_events(Entries=[...])`` itself
publishes to the *classic* bus and nobody on the new bus ever sees the event. The Agents
tenant-deprovision worker did exactly that for its ``TenantDataErased``
acknowledgement, so no tenant could reach ``TenantErasureVerified``: the call succeeded, the
ack was lost, and nothing logged a failure.

``shared_utilities.events`` (``publish_event``, ``publish_detail``, ``publish_raw_detail``,
``put_entries_or_raise``) picks the transport, checks ``FailedEntryCount``, and counts a
rejected entry. This sweep (AST, so prose and policy documents cannot trip it) fails on a
call to ``.put_events(...)`` that passes ``Entries=`` in any non-test module under
``backend/src``, unless the module is on :data:`_RAW_PUBLISHERS` with its reason.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parents[2] / "src"

#: Modules that cannot use the shared publisher, and why. Add to this only when the
#: module runs outside the shared layer or must publish to a bus it does not own.
_RAW_PUBLISHERS: dict[str, str] = {
    # The custom authorizer is its own package with no shared layer; it carries its own
    # EventsV2 client and a classic fallback.
    "backend/src/auth/custom_authorizer/audit_emitter.py": "authorizer package, own V2 client",
    # Runs in a model location's own account, where the platform layer and bus do not exist.
    "backend/src/models/runtime/location_code/modelctl_agent/handler.py": "location-account agent",
    # Picks EventsV2 first (publish_raw_detail) and only falls back to the classic bus
    # when the deployment has no V2 bus.
    "backend/src/pipelines/workers/trigger/handler.py": "V2 first, classic only without V2",
    # The webhooks ingress owns both transports behind its own adapter (V2 client and classic).
    "backend/src/webhooks/infra/aws_adapters.py": "ingress adapter with a V2 and a classic client",
}

_SKIP_PARTS = {"__pycache__", "tests", ".venv", "venv", "site-packages", "node_modules"}


def _raw_publish_calls() -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for path in sorted(BACKEND_SRC.rglob("*.py")):
        if _SKIP_PARTS.intersection(path.parts) or path.name in {"conftest.py"}:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - the build would fail first
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "put_events"
                and any(kw.arg == "Entries" for kw in node.keywords)
            ):
                rel = path.relative_to(BACKEND_SRC.parents[1]).as_posix()
                found.setdefault(rel, []).append(node.lineno)
    return found


def test_the_sweep_sees_raw_publishers() -> None:
    assert _raw_publish_calls(), "the sweep found no put_events call; it is not looking"


def test_no_worker_publishes_domain_events_on_the_classic_bus() -> None:
    offenders = {
        rel: lines for rel, lines in _raw_publish_calls().items() if rel not in _RAW_PUBLISHERS
    }
    assert not offenders, (
        "These modules call put_events(Entries=...) directly, which publishes to the classic "
        "bus only. Publish through shared_utilities.events (publish_event, publish_detail, "
        f"publish_raw_detail or put_entries_or_raise): {offenders}"
    )


def test_every_exemption_is_still_a_raw_publisher() -> None:
    stale = sorted(set(_RAW_PUBLISHERS) - set(_raw_publish_calls()))
    assert not stale, f"Remove these from _RAW_PUBLISHERS, they no longer publish raw: {stale}"
