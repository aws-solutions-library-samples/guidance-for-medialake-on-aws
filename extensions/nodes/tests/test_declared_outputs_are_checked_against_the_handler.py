"""Every node version that declares an ``output_schema`` holds it to its real handler.

Why this exists
---------------
Gate G15 resolves every shipped ``{{nodes.<alias>.output.<path>}}`` reference against the
producer's ``output_schema``. It checks the REFERENCE against the DECLARATION; nothing
checked the declaration against the handler. So a declaration could be wrong in either
direction and stay green: ``update-asset-metadata`` declared ``segments_written.count``
when it never emitted it, and a returned field nobody declared is one the
canvas picker never offers and G15 can never check.

``medialake_node_core.output_contract.assert_output_matches_manifest`` closes that for one
node when its suite calls it. This file makes calling it the rule rather than a
courtesy: a node version that declares a schema must either

* run the check in its own ``tests/`` (a built node — the check needs the real handler), or
* be named in :data:`_CHECKED_ELSEWHERE` with the test that runs it (a buildless node,
  e.g. a trigger, whose "handler" is platform code that lives elsewhere), or
* be on :data:`_UNCHECKED`, the versions that declared a schema before this rule existed.

``_UNCHECKED`` may shrink and never grow. An entry that is now checked, no longer
declares a schema, or no longer exists fails here, so the list cannot quietly rot — and
a producer coming off gate G15's pending list (by declaring a schema) cannot do so
without a check, because it is not on this one.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
NODES = REPO_ROOT / "extensions" / "nodes"

#: What a node's own suite calls.
_CHECK = "assert_output_matches_manifest"

#: Buildless producers whose output is built by platform code: ``node@version`` -> the
#: repo-relative test that runs the check over what that code emits.
_CHECKED_ELSEWHERE: dict[str, str] = {
    "asset-conditions-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    "connector-ingest-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    "manual-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    # The settlement consumer composes the envelope; the worker writes it as-is.
    "batch-settled-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    "webhook-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    "metadata-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    "pipeline-event-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    "representation-registered-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
    # Its output.json is written by the async-job router on completion, not its handler.
    "wait-for-async-job@1.0.0": "backend/tests/pipelines/test_async_completion_output_schema.py",
    # The same router writes Result; the compiled state machine writes Timed Out.
    "wait-for-callback@1.0.0": "backend/tests/pipelines/test_async_completion_output_schema.py",
    # The fan-out item envelope is written by the trigger worker.
    "service-event-trigger@1.0.0": "backend/tests/pipelines/test_trigger_output_schema.py",
}

#: Versions that declared a schema before the rule. SHRINK ONLY — add the check to the
#: node's suite and delete its line; never add one.
_UNCHECKED: frozenset[str] = frozenset(
    {
        "mediaconvert-proxy-finalize@1.0.0",
    }
)


def _versions() -> dict[str, Path]:
    """``node@version`` -> version directory, for every node manifest."""
    out: dict[str, Path] = {}
    for manifest in sorted(NODES.glob("*/*/node-manifest.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        out[f"{data['node_id']}@{data['version']}"] = manifest.parent
    return out


def _declares(version_dir: Path) -> bool:
    data = json.loads((version_dir / "node-manifest.json").read_text(encoding="utf-8"))
    outputs = (data.get("connections") or {}).get("outputs") or []
    return any(h.get("output_schema") for h in outputs)


def _checks_itself(version_dir: Path) -> bool:
    tests = version_dir / "tests"
    return tests.is_dir() and any(
        _CHECK in path.read_text(encoding="utf-8") for path in tests.rglob("*.py")
    )


def _checked_elsewhere(key: str) -> bool:
    path = REPO_ROOT / _CHECKED_ELSEWHERE[key]
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    return _CHECK in text and key.split("@", 1)[0] in text


def test_every_declared_schema_is_checked_against_what_is_emitted() -> None:
    versions = _versions()
    declaring = {key for key, path in versions.items() if _declares(path)}
    assert declaring, "no node declares an output_schema — the manifest scan has gone stale"
    unchecked = sorted(
        key
        for key in declaring
        if not _checks_itself(versions[key])
        and not (key in _CHECKED_ELSEWHERE and _checked_elsewhere(key))
        and key not in _UNCHECKED
    )
    assert not unchecked, (
        f"these node versions declare an output_schema that nothing holds to the handler: "
        f"{unchecked}. Call medialake_node_core.output_contract.{_CHECK} from the "
        "version's tests/ over every output shape the handler returns (a buildless node: "
        "from the test of the code that builds its output, registered in _CHECKED_ELSEWHERE)."
    )


def test_the_unchecked_list_only_shrinks() -> None:
    versions = _versions()
    stale = {
        key: (
            "no such node version"
            if key not in versions
            else "declares no output_schema"
            if not _declares(versions[key])
            else "is now checked — delete the entry"
            if _checks_itself(versions[key])
            else None
        )
        for key in _UNCHECKED
    }
    stale = {key: why for key, why in stale.items() if why}
    assert not stale, f"_UNCHECKED entries to remove: {stale}"


def test_every_elsewhere_entry_names_a_test_that_runs_the_check() -> None:
    versions = _versions()
    broken = sorted(
        key
        for key in _CHECKED_ELSEWHERE
        if key not in versions or not _declares(versions[key]) or not _checked_elsewhere(key)
    )
    assert not broken, (
        f"_CHECKED_ELSEWHERE entries whose test is missing, does not run {_CHECK}, does "
        f"not name the node, or whose node declares no schema: {broken}"
    )


def test_the_scan_recognises_a_real_check() -> None:
    """Non-vacuous: a suite known to run the check is seen as running it."""
    versions = _versions()
    assert _checks_itself(versions["update-asset-metadata@1.0.0"])
    assert not _checks_itself(versions["mediaconvert-proxy-finalize@1.0.0"])
