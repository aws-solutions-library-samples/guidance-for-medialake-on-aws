"""Every async-job completion rule must have a matching correlation registry entry.

An asynchronous pipeline node parks its execution on a Step Functions task token
and is resumed by the provider's own completion event. Three declarations have to
agree for that to happen, and they live in three different places:

1. an EventBridge rule in ``infra/constructs/domain/async_job_infra.py`` routing
   the source to the completion queue,
2. the source's entry in ``CORRELATION_PATHS`` / ``STATUS_PATHS`` /
   ``SUCCESS_VALUES`` / ``FAILURE_VALUES`` in the router
   (``backend/src/pipelines/workers/async_job_router/correlation.py``),
3. a way to resolve the tenant — either ``TENANT_PATHS`` or ``TENANT_PARSERS``.

A mismatch does not fail anything. The router cannot classify an event whose
source it does not know, so it logs a skip and drops the record; a rule with no
registry entry therefore leaves every execution on that provider parked until the
stale-job sweeper fails it at its deadline — which for the default 6-hour timeout
means the failure surfaces hours later, on a different day's dashboard, with no
link back to the missing entry.

That is not hypothetical either: ``aws.transcribe`` shipped with a rule, a
correlation path, a status path and success/failure values, and a ``TENANT_PATHS``
entry pointing at ``detail.userMetadata.tenant_id`` — a field a Transcribe event
does not carry and ``StartTranscriptionJob`` cannot set. Every completion event
would have been dropped. This test is what makes the next such omission fail
here rather than in production.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_INFRA_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _INFRA_ROOT.parent

_ASYNC_JOB_INFRA = _INFRA_ROOT / "constructs" / "domain" / "async_job_infra.py"
_CORRELATION = (
    _REPO_ROOT / "backend" / "src" / "pipelines" / "workers" / "async_job_router" / "correlation.py"
)

#: Sources the router handles that are NOT AWS-service EventBridge rules.
#:
#: These arrive on the application bus from this platform's own services, or via
#: the webhook completion route, so they have no rule in ``async_job_infra.py``.
_NON_AWS_SOURCES = {"media-lake.nodes", "media-lake.models"}


def _rule_sources() -> set[str]:
    """AWS event sources that async_job_infra.py routes to the completion queue.

    Collects EVERY element of each `source=[...]` list, not only single-item lists. The
    original pattern required exactly one string inside the brackets, so a rule written
    as `source=["aws.transcribe", "aws.mediaconvert"]` matched nothing and BOTH sources
    escaped the parity check — the same silent gap this module exists to close, one level
    up in the tooling.
    """
    text = _ASYNC_JOB_INFRA.read_text(encoding="utf-8")
    sources: set[str] = set()
    for group in re.findall(r"source=\[([^\]]*)\]", text):
        sources.update(re.findall(r'"(aws\.[a-z0-9.\-]+)"', group))
    return sources


def _registry_keys() -> dict[str, set[str]]:
    """The literal dict keys of every source registry in correlation.py.

    Parsed rather than imported: this test lives under ``infra/`` and the router
    module is a Lambda handler under ``backend/src/`` with its own import path.
    """
    tree = ast.parse(_CORRELATION.read_text(encoding="utf-8"))
    wanted = {
        "CORRELATION_PATHS",
        "STATUS_PATHS",
        "SUCCESS_VALUES",
        "FAILURE_VALUES",
        "TENANT_PATHS",
        "TENANT_PARSERS",
    }
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign | ast.Assign):
            continue
        targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if not names or names[0] not in wanted:
            continue
        if not isinstance(node.value, ast.Dict):
            continue
        found[names[0]] = {
            key.value
            for key in node.value.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }
    missing = wanted - set(found)
    assert not missing, f"correlation.py no longer declares: {sorted(missing)}"
    return found


def test_every_completion_rule_source_is_in_the_correlation_registry():
    """A rule without a registry entry drops every event it routes."""
    registries = _registry_keys()
    rule_sources = _rule_sources()
    assert rule_sources, "no aws.* completion rules found — did the pattern change?"

    for registry in ("CORRELATION_PATHS", "STATUS_PATHS", "SUCCESS_VALUES", "FAILURE_VALUES"):
        missing = rule_sources - registries[registry]
        assert not missing, (
            f"{sorted(missing)} has an EventBridge completion rule but no "
            f"{registry} entry — the router cannot classify its events and every "
            f"execution waiting on that provider will hang until its deadline"
        )


def test_every_registry_source_has_exactly_one_way_to_resolve_its_tenant():
    """A tenant that cannot be resolved is a dropped record, not an error."""
    registries = _registry_keys()
    paths = registries["TENANT_PATHS"]
    parsers = registries["TENANT_PARSERS"]

    overlap = paths & parsers
    assert not overlap, (
        f"{sorted(overlap)} appears in BOTH TENANT_PATHS and TENANT_PARSERS — "
        "two answers to one question, and only one of them is used"
    )

    for source in registries["CORRELATION_PATHS"]:
        assert source in paths or source in parsers, (
            f"{source!r} can correlate a job id but not a tenant, so the router "
            "will drop its completion events"
        )


def test_transcribe_tenant_is_parsed_not_read_from_the_event():
    """Pinned because the path form is unfixable for this source.

    A ``Transcribe Job State Change`` event's detail is only
    ``{TranscriptionJobName, TranscriptionJobStatus}`` plus ``FailureReason`` on
    failure. There is no caller metadata anywhere in it and
    ``StartTranscriptionJob`` has no parameter that would add any, so any dot-path
    would resolve to nothing. The tenant is encoded in the job NAME instead.
    """
    registries = _registry_keys()
    assert "aws.transcribe" in registries["TENANT_PARSERS"]
    assert "aws.transcribe" not in registries["TENANT_PATHS"]


def test_non_aws_sources_are_not_expected_to_have_rules():
    """Guards the assumption this file's parity check rests on."""
    registries = _registry_keys()
    rule_sources = _rule_sources()
    for source in _NON_AWS_SOURCES:
        assert source in registries["CORRELATION_PATHS"], (
            f"{source!r} is no longer a router source — update _NON_AWS_SOURCES"
        )
        assert source not in rule_sources
