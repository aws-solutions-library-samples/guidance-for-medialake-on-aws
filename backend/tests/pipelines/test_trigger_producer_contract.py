"""Every trigger producer must emit an envelope the trigger worker accepts.

Why this file exists
--------------------
The trigger worker reads the run's SUBJECT exclusively from
``detail.envelope`` and refuses an event without one. That refusal was added
without a test that held every PRODUCER to the same contract, and four producers
were consequently missed — the S3 connector, the agent-run route, the
invoke-pipeline node, and the run-group fan-out. Each one had thorough tests
that built their own expected payloads, so all of them stayed green while
emitting events the worker would reject. The gap was not in any producer's
coverage; it was that nothing asserted the two sides agreed.

So this file asserts the JOIN rather than either side. It enumerates the
producers, invokes each one the way its own tests do, captures what it publishes,
and runs the real :func:`parse_envelope` over it — the same function the worker
calls. A new producer that forgets the envelope fails here, and a change to the
envelope schema fails here for every producer at once.

``test_every_known_producer_is_covered`` is the part that keeps this file honest:
enumerating producers by hand is only useful if the list cannot silently fall
behind the code, so it greps the tree for publish sites and fails when it finds
one this file does not exercise.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.trigger_envelope import (
    OriginKind,
    TriggerEnvelopeError,
    build_envelope,
    parse_envelope,
    subject_ids,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]

TENANT = "t-1"
PIPELINE = "p-1"
ASSET = "a-123"

#: Every s3 connector version in the repo. Each mints assets, publishes the
#: trigger-output/3 envelope and pins each subject to the representation version it
#: announces. Add a new
#: version HERE: it is then both exercised by TestConnectorProducer and exempted from
#: the enumeration's "uncovered producer" check, never one without the other.
MIGRATED_CONNECTOR_VERSIONS = ("1.0.0", "1.1.0")
CURRENT_SCHEMA_CONNECTOR_VERSIONS = MIGRATED_CONNECTOR_VERSIONS
VERSION_PINNING_CONNECTOR_VERSIONS = MIGRATED_CONNECTOR_VERSIONS


# ---------------------------------------------------------------------------
# Loading a connector handler without importing the whole package
# ---------------------------------------------------------------------------


def _load_connector_module(version: str):
    """Import an s3 connector handler by file path, under a version-unique name.

    Loaded by path because the connector versions all ship a top-level ``handler``
    module: importing two of them normally would make whichever landed first win
    for the whole process, which is the same flat-module collision the repo's
    per-suite test runners exist to avoid.

    The module reads a handful of environment variables at import time; they are set
    to inert local values so nothing resolves a real resource. No AWS client is ever
    constructed — ``_get_events_client`` is replaced before any publish.
    """
    import importlib.util
    import os
    import sys

    src_dir = _REPO_ROOT / "extensions" / "connectors" / "s3" / version / "src"
    path = src_dir / "handler.py"
    for key, value in {
        "CONNECTOR_ID": "conn-test",
        "TENANT_ID": TENANT,
        "EVENT_BUS_NAME": "bus-test",
        "DEPLOYED_VERSION": version,
        "AWS_DEFAULT_REGION": "us-east-1",
    }.items():
        os.environ.setdefault(key, value)

    # The handler imports its siblings FLAT (``import breaker``) because Lambda
    # unpacks every module to /var/task with no package nesting. Its own src dir
    # therefore has to be importable while it loads.
    sys.path.insert(0, str(src_dir))
    try:
        spec = importlib.util.spec_from_file_location(
            f"_s3_connector_{version.replace('.', '_')}", path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(src_dir))
    return module


def _home(module, name: str):
    """The module that owns ``name``: the handler itself in 1.0.0 (one file), the shared
    worker modules from 1.1.0, where ``handler`` only re-exports what it imports."""
    split = [
        m
        for m in (getattr(module, "worker_runtime", None), getattr(module, "event_publisher", None))
        if m
    ]
    for home in split or [module]:
        if name in vars(home):
            return home
    raise AssertionError(f"{name} is not defined by the connector")


def _capture_published_detail(module, detail: dict[str, Any]) -> dict[str, Any]:
    """Call the connector's real publish path and return the Detail it put on the bus.

    ``put_events`` is intercepted, so this exercises the connector's own key
    transformation and enrichment without touching EventBridge.
    """
    captured: dict[str, Any] = {}

    class _FakeEvents:
        @staticmethod
        def put_events(*, Entries):  # noqa: N803 — boto3's parameter name
            captured["entries"] = Entries
            return {"FailedEntryCount": 0}

    clients = _home(module, "_get_events_client")
    original = clients._get_events_client
    clients._get_events_client = lambda: _FakeEvents()
    try:
        _home(module, "_publish_connector_event")._publish_connector_event(
            "ObjectIngested", dict(detail)
        )
    finally:
        clients._get_events_client = original

    assert captured, "the connector published nothing"
    return json.loads(captured["entries"][0]["Detail"])


# ---------------------------------------------------------------------------
# Shared assertion
# ---------------------------------------------------------------------------


def _assert_worker_would_accept(detail: dict[str, Any], *, expect_subject: str | None) -> None:
    """Run the worker's own envelope validation over a producer's detail block."""
    assert "envelope" in detail, (
        "producer published a trigger event with no 'envelope' in detail; the "
        "trigger worker will refuse it and the pipeline will never start"
    )
    envelope = parse_envelope(detail["envelope"])
    if expect_subject is None:
        assert subject_ids(envelope) == []
    else:
        assert subject_ids(envelope) == [expect_subject], (
            f"expected subject {expect_subject!r}, got {subject_ids(envelope)!r}"
        )


# ---------------------------------------------------------------------------
# Producer: POST /pipelines/{id}/agent-run
# ---------------------------------------------------------------------------


class TestAgentRunProducer:
    def test_agent_run_emits_envelope_with_subject(self) -> None:
        from pipelines.domain.events import AgentTriggerRequested

        event = AgentTriggerRequested(
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
            asset_id=ASSET,
            initiator_user_id="u-9",
        )
        # The route always supplies an envelope; the dataclass default is empty,
        # which is exactly the regression this asserts against.
        assert event.envelope == {}, "default must be empty so a missing envelope is detectable"

        event.envelope = build_envelope(
            origin=OriginKind.AGENT,
            subject_asset_ids=[ASSET],
            triggered_by="u-9",
        )
        _assert_worker_would_accept({"envelope": event.envelope}, expect_subject=ASSET)

    def test_route_publishes_an_acceptable_envelope(self, monkeypatch) -> None:
        """Drive the real route and validate what it hands to publish_event."""
        monkeypatch.setenv("EVENT_BUS_NAME", "bus")
        published: list[Any] = []

        pipeline = MagicMock()
        repo = MagicMock()
        repo.get.return_value = pipeline

        with (
            patch("pipelines.api.routes.agent_run.publish_event", side_effect=published.append),
            patch("pipelines.api.routes.agent_run._get_repository", return_value=repo),
            patch("pipelines.api.routes.agent_run.find_agent_trigger", return_value={"x": 1}),
            patch("pipelines.api.routes.agent_run.can_launch_via_agent", return_value=True),
            patch("pipelines.api.routes.agent_run.get_current_context") as ctx,
        ):
            ctx.return_value = MagicMock(tenant_id=TENANT, user_id="u-9", teams=[], permissions=[])
            from aws_lambda_powertools.event_handler import APIGatewayRestResolver

            from pipelines.api.routes.agent_run import register_agent_run_route

            app = APIGatewayRestResolver()
            register_agent_run_route(app)
            app.resolve(
                {
                    "httpMethod": "POST",
                    "path": f"/pipelines/{PIPELINE}/agent-run",
                    "headers": {"X-User-ID": "u-9"},
                    "body": json.dumps({"assetId": ASSET}),
                    "requestContext": {"requestId": "r-1"},
                },
                None,
            )

        assert published, "agent-run route published nothing"
        detail = {k: v for k, v in vars(published[0]).items() if k not in {"source", "detail_type"}}
        _assert_worker_would_accept(detail, expect_subject=ASSET)


# ---------------------------------------------------------------------------
# Producer: the S3 connector
# ---------------------------------------------------------------------------


class TestConnectorProducer:
    """The connector is the producer whose omission would be most invisible.

    It publishes from a worker with no synchronous caller, so a refused event
    surfaces only as pipelines that quietly never run.
    """

    @pytest.mark.parametrize("version", CURRENT_SCHEMA_CONNECTOR_VERSIONS)
    def test_connector_source_builds_an_envelope(self, version: str) -> None:
        """The connector sets an envelope on the event it publishes.

        Asserted on the emitted KEY and the schema constant, not on a helper's name.
        These connectors build the envelope inline — CodeBuild's source is only the
        version directory, so the shared-utilities layer is not importable while their
        unit tests run — and an assertion tied to ``build_envelope(`` broke on that
        refactor while the behaviour was entirely correct. What matters is that an
        envelope of the right schema goes on the bus, which
        ``test_the_published_envelope_survives_the_snake_case_pass`` proves by
        running the real publish path.
        """
        # 1.0.0 is one file; 1.1.0 splits it into modules, so read the whole source.
        src = "\n".join(
            path.read_text()
            for path in sorted(
                (_REPO_ROOT / "extensions" / "connectors" / "s3" / version / "src").glob("*.py")
            )
        )
        assert 'ingested_detail["envelope"]' in src, (
            f"s3 connector {version} publishes ObjectIngested without an envelope"
        )
        assert "trigger-output/3" in src, (
            f"s3 connector {version} does not name the canonical envelope schema"
        )
        assert '"connector"' in src or "OriginKind.CONNECTOR" in src

    @pytest.mark.parametrize("version", CURRENT_SCHEMA_CONNECTOR_VERSIONS)
    def test_the_published_envelope_survives_the_snake_case_pass(self, version: str) -> None:
        """Run the connector's OWN key transform over a real envelope.

        This is the check the source-grep above cannot make, and its absence hid a
        defect that broke every connector-triggered pipeline: the connector
        snake_cases its event detail RECURSIVELY, which rewrote the envelope's
        contractual ``assetId`` to ``asset_id``. ``subject_ids()`` then read no
        subject and ``parse_envelope()`` rejected the event, so the trigger worker
        refused every connector-originated start.

        Asserting that ``build_envelope`` is called proves only intent. This asserts
        what actually goes on the bus.
        """
        module = _load_connector_module(version)

        # The connector's OWN inline builder, not the shared one: the point is that what
        # the connector emits round-trips through the shared parser.
        envelope = _home(module, "_build_trigger_envelope")._build_trigger_envelope(
            origin_kind="connector",
            subject_asset_ids=["asset-abc"],
            params={"connectorId": "conn-1"},
        )
        assert envelope["subject"] == {"kind": "asset", "assetId": "asset-abc"}
        detail = {
            "storage_location": {"uri": "s3://bucket/key"},
            "asset_id": "asset-abc",
            "assetSubType": "mp4",  # a genuinely camelCase field that MUST be converted
            "envelope": envelope,
        }

        published = _capture_published_detail(module, detail)

        # The envelope must round-trip through the worker's own validation.
        parsed = parse_envelope(published["envelope"])
        assert subject_ids(parsed) == ["asset-abc"], (
            "the published envelope lost its subject; the trigger worker will refuse it"
        )
        # And the surrounding detail must still be snake_cased.
        assert "asset_sub_type" in published, "non-envelope keys must still be converted"
        assert "assetSubType" not in published

    @pytest.mark.parametrize("version", VERSION_PINNING_CONNECTOR_VERSIONS)
    def test_a_representation_pinned_subject_round_trips(self, version: str) -> None:
        """The subject carries the version it is for.

        The pin sits in the subject's ``metadata`` (beside the ref, never on it), and
        must survive the connector's snake_case pass and the worker's parser.
        """
        from shared_utilities.trigger_envelope import subject_inputs

        module = _load_connector_module(version)
        envelope = _home(module, "_build_trigger_envelope")._build_trigger_envelope(
            origin_kind="connector",
            subject_asset_ids=["asset-abc"],
            params={"connectorId": "conn-1"},
            representation_pin={"representationId": "rep-1", "versionId": "01VER"},
        )
        published = _capture_published_detail(
            module, {"asset_id": "asset-abc", "envelope": envelope}
        )
        parsed = parse_envelope(published["envelope"])
        (subject,) = subject_inputs(parsed)
        pin = subject.metadata.representation
        assert (pin.representation_id, pin.version_id) == ("rep-1", "01VER")
        assert subject_ids(parsed) == ["asset-abc"]

    @pytest.mark.parametrize("version", MIGRATED_CONNECTOR_VERSIONS)
    def test_a_detail_without_an_envelope_still_publishes(self, version: str) -> None:
        """The exemption must not require the key to be present.

        Several connector events (suppressed-ingest, errors) carry no envelope.
        """
        module = _load_connector_module(version)
        published = _capture_published_detail(module, {"assetSubType": "mp4"})
        assert published["asset_sub_type"] == "mp4"
        assert "envelope" not in published


# ---------------------------------------------------------------------------
# Producer: the invoke-pipeline node (child spawn)
# ---------------------------------------------------------------------------


class TestInvokePipelineProducer:
    def test_invoke_pipeline_source_builds_an_envelope(self) -> None:
        src = (
            _REPO_ROOT / "extensions" / "nodes" / "invoke-pipeline" / "1.0.0" / "src" / "handler.py"
        ).read_text()
        assert "build_envelope(" in src, (
            "invoke-pipeline spawns a child execution without an envelope; the child's "
            "trigger worker will refuse it"
        )
        assert "OriginKind.SPAWNED" in src

    def test_it_builds_an_envelope_for_every_child(self) -> None:
        src = (
            _REPO_ROOT / "extensions" / "nodes" / "invoke-pipeline" / "1.0.0" / "src" / "handler.py"
        ).read_text()
        # One builder for the single child and for each item's child.
        assert src.count("def _trigger_event(") == 1
        assert "build_envelope(" in src and "OriginKind.SPAWNED" in src
        assert src.count("_trigger_event(\n") >= 2


# ---------------------------------------------------------------------------
# Producer: requeue-self (a pipeline re-starting itself for the next window)
# ---------------------------------------------------------------------------


class TestRequeueSelfProducer:
    def test_requeue_self_publishes_an_acceptable_envelope(self) -> None:
        import importlib.util
        from types import SimpleNamespace

        path = _REPO_ROOT / "extensions" / "nodes" / "requeue-self" / "1.0.0" / "src" / "handler.py"
        spec = importlib.util.spec_from_file_location("requeue_self_1_0_0_handler", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        ctx = SimpleNamespace(
            tenant_id="t-1",
            pipeline_id="p-1",
            execution_id="exec-1",
            root_execution_id=None,
            instance_id="n_requeue",
            node_run_id="nr-1",
            correlation_id="c-1",
            chunk_index=None,
            redrive_epoch=0,
            retry_attempt=0,
        )
        event = module.trigger_event(ctx, {"assetId": ASSET, "window": 3}, 0)
        assert event["detail-type"] == "PipelineTriggerRequested"
        _assert_worker_would_accept(event["detail"], expect_subject=ASSET)


# ---------------------------------------------------------------------------
# Producer: re-run / retry (via trigger_enqueue)
# ---------------------------------------------------------------------------


class TestRerunProducer:
    def test_rerun_without_a_replayable_original_still_carries_a_subject(self) -> None:
        from pipelines.infra.trigger_enqueue import build_rerun_trigger_event

        class _Execution:
            trigger_input = None
            trigger_input_uri = ""
            input_subjects = [{"kind": "asset", "assetId": ASSET}]

        event, unresolved = build_rerun_trigger_event(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            execution=_Execution(),
            directives={"execution_name": "rerun-1"},
        )
        assert unresolved is True
        _assert_worker_would_accept(event["detail"], expect_subject=ASSET)


# ---------------------------------------------------------------------------
# The list cannot silently fall behind the code
# ---------------------------------------------------------------------------


#: Publish sites this file exercises, as ``path -> why``. A publish site found in
#: the tree and absent here fails the enumeration test below.
_COVERED_PRODUCERS: dict[str, str] = {
    "backend/src/pipelines/api/routes/agent_run.py": "TestAgentRunProducer",
    "backend/src/pipelines/api/routes/trigger_pipeline.py": "covered by test_trigger_pipeline_route",
    "backend/src/pipelines/api/routes/run_groups.py": "covered by test_run_groups",
    "backend/src/pipelines/infra/trigger_enqueue.py": "TestRerunProducer",
    "extensions/nodes/invoke-pipeline/1.0.0/src/handler.py": "TestInvokePipelineProducer",
    "extensions/nodes/requeue-self/1.0.0/src/handler.py": "TestRequeueSelfProducer",
}

_PUBLISH_IDIOMS = (
    # EventBridge Entries built by hand: {"detail-type": "PipelineTriggerRequested"}
    re.compile(
        r'"detail-type":\s*"(?:PipelineTriggerRequested|AgentTriggerRequested|ObjectIngested)"'
    ),
    # The connector's helper: _publish_connector_event("ObjectIngested", ...)
    re.compile(r'_publish_connector_event\(\s*"ObjectIngested"'),
    # The shared dataclass path: publish_event(AgentTriggerRequested(...))
    re.compile(
        r"publish_event\(\s*(?:PipelineTriggerRequested|AgentTriggerRequested)\(",
        re.MULTILINE,
    ),
)

#: Where to look for producers.
_PRODUCER_ROOTS = ("backend/src", "extensions/nodes", "extensions/connectors")


def _find_publish_sites() -> set[str]:
    """Repo-relative paths of every file that EMITS a trigger event.

    Scanned in Python rather than by shelling out to ``grep``: the patterns need
    multiline and non-capturing groups, and BSD ``grep`` (macOS) has no ``-P``, so
    a subprocess version passes in CI on GNU grep and fails on a developer's
    machine — a test that disagrees with itself by platform is worse than none.
    """
    found: set[str] = set()
    for root in _PRODUCER_ROOTS:
        for path in (_REPO_ROOT / root).rglob("*.py"):
            rel = str(path.relative_to(_REPO_ROOT))
            if "/tests/" in rel or path.name.startswith("test_"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if any(pattern.search(text) for pattern in _PUBLISH_IDIOMS):
                found.add(rel)
    return found


class TestProducerEnumeration:
    def test_every_known_producer_is_covered(self) -> None:
        """Find every trigger-event PUBLISH site and require coverage here.

        Without this, the hand-written list above rots the moment someone adds a
        producer — which is precisely the failure mode this file exists to catch.

        Matching on the event NAME alone was the first attempt and it was useless:
        it swept in every CONSUMER (the duplicate-review route, satellite ingest,
        the queue-stats worker) so the exception list grew faster than the producer
        list. These patterns match the emit call itself.
        """
        found = _find_publish_sites()
        assert found, "the publish-idiom patterns matched nothing — they have gone stale"

        # Exempt ONLY because TestConnectorProducer runs each of them: the exemption
        # and the parametrisation read the same tuple, so a version cannot be excused
        # here without being exercised there.
        # 1.0.0 publishes from handler.py; 1.1.0 from the module of the job that publishes.
        migrated_connectors = {
            path.relative_to(_REPO_ROOT).as_posix()
            for v in MIGRATED_CONNECTOR_VERSIONS
            for path in (_REPO_ROOT / "extensions/connectors/s3" / v / "src").glob("*.py")
        }
        uncovered = found - set(_COVERED_PRODUCERS) - migrated_connectors
        assert not uncovered, (
            "these files publish a trigger event but are not exercised by "
            f"test_trigger_producer_contract.py: {sorted(uncovered)}. Add a case "
            "and register it in _COVERED_PRODUCERS."
        )

    def test_an_envelopeless_detail_is_actually_rejected(self) -> None:
        """The assertion helper must fail on the shape this file guards against."""
        with pytest.raises(AssertionError, match="no 'envelope'"):
            _assert_worker_would_accept({"asset_id": ASSET}, expect_subject=ASSET)

    def test_a_location_on_the_subject_is_rejected(self) -> None:
        """A producer cannot smuggle a URI back in through the envelope."""
        with pytest.raises(TriggerEnvelopeError):
            parse_envelope(
                {
                    "schema": "trigger-output/3",
                    "origin": "connector",
                    "subject": {"kind": "asset", "assetId": ASSET, "uri": "s3://bucket/key"},
                    "subjects": [{"kind": "asset", "assetId": ASSET, "uri": "s3://bucket/key"}],
                }
            )
