"""Catalog-Driven Deploy behavioural tests.

Covers:
* PIPE_014 validation for node types unknown to the catalog and
  fail-closed save/validate when the catalog is unreachable.
* Deploy-time runtime profiles from catalog manifests
  (lambda_profile / default_timeout_seconds / runtime_profile overrides)
  and fail-closed deploy-time resolution.
* Integration_reference resolution: env injection, IAM scoping
  input, and fail-closed behaviour on unresolvable references.
* Fleet re-validation against the catalog.
"""

from __future__ import annotations

import sys

from domain.models import EdgeConfig, NodeConfig
from domain.validation import (
    validate_node_types_known,
    validate_pipeline_configuration,
)

from tests.shipped_templates import resource_dir


def _node(node_type: str = "s3-copy", instance_id: str = "n_1", **kwargs) -> NodeConfig:
    defaults = {
        "instance_id": instance_id,
        "node_type": node_type,
        "alias": node_type.replace("-", "_")[:32],
        "category": "media_processing",
        "execution_pattern": "lambda",
        "position": {},
        "configuration": {},
        "retry_policy": None,
        "version": None,
    }
    defaults.update(kwargs)
    return NodeConfig(**defaults)


# ---------------------------------------------------------------------------
# PIPE_014 catalog-membership validation
# ---------------------------------------------------------------------------


class TestValidateNodeTypesKnown:
    def test_known_types_pass(self):
        result = validate_node_types_known([_node("s3-copy")], {"s3-copy"})
        assert result.is_valid

    def test_unknown_type_fails_with_pipe_014(self):
        result = validate_node_types_known([_node("ghost-node")], {"s3-copy"})
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_014"
        assert "ghost-node" in result.errors[0].message

    def test_configuration_wrapper_includes_catalog_check(self):
        result = validate_pipeline_configuration(
            [_node("ghost-node")],
            [],
            "my-pipeline",
            node_definitions={},
            known_node_types=set(),
        )
        assert any(e.code == "PIPE_014" for e in result.errors)

    def test_wrapper_backward_compatible_without_catalog(self):
        # No catalog args — behaves exactly as before (no PIPE_014 pass).
        result = validate_pipeline_configuration([_node("anything")], [], "my-pipeline")
        assert result.is_valid


# ---------------------------------------------------------------------------
# Integration_reference resolution
# ---------------------------------------------------------------------------
#
# Re-implemented by the node-credentials feature (one ML_NODE_INTEGRATIONS env var
# per node, per-node SourceFunctionArn-conditioned grants). Covered by
# tests/pipelines/test_integration_bindings.py.


# ---------------------------------------------------------------------------
# Fleet re-validation
# ---------------------------------------------------------------------------


class TestFleetRevalidation:
    @staticmethod
    def _stub_scan(monkeypatch, items):
        from pipelines.workers import fleet_revalidation

        monkeypatch.setattr(
            fleet_revalidation.handler,
            "_scan_pipelines",
            lambda table, tenant_id=None: items,
        )

    @staticmethod
    def _pipeline_item(pipeline_id: str, node_types: list[str]) -> dict:
        import json as _json

        nodes = [
            {
                "instance_id": f"n_{i}",
                "node_type": nt,
                "alias": nt.replace("-", "_")[:32],
                "category": "media_processing",
                "execution_pattern": "lambda",
                "position": {},
                "configuration": {},
                "retry_policy": None,
                "version": None,
            }
            for i, nt in enumerate(node_types)
        ]
        return {
            "PK": "TENANT#t_1",
            "SK": f"PIPELINE#{pipeline_id}",
            "pipeline_id": pipeline_id,
            "tenant_id": "t_1",
            "name": f"pipe-{pipeline_id}",
            "description": "",
            "active": True,
            "status": "deployed",
            "configuration": _json.dumps({"nodes": nodes, "edges": [], "settings": {}}),
            "created_by": "u_1",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }

    def test_all_valid_fleet(self, monkeypatch):
        from pipelines.workers.fleet_revalidation.handler import revalidate_fleet

        self._stub_scan(monkeypatch, [self._pipeline_item("p1", ["s3-copy"])])

        def resolver(node_types, node_versions=None):
            return {}, set(node_types)

        result = revalidate_fleet({}, table_name="t", catalog_resolver=resolver)
        assert result["total"] == 1
        assert result["valid"] == 1
        assert result["invalid"] == []
        assert result["catalog_unreachable"] is False

    def test_unknown_node_type_reported_invalid(self, monkeypatch):
        from pipelines.workers.fleet_revalidation.handler import revalidate_fleet

        self._stub_scan(monkeypatch, [self._pipeline_item("p1", ["ghost-node"])])

        def resolver(node_types, node_versions=None):
            return {}, set()  # catalog knows nothing

        result = revalidate_fleet({}, table_name="t", catalog_resolver=resolver)
        assert result["valid"] == 0
        assert len(result["invalid"]) == 1
        assert result["invalid"][0]["errors"][0]["code"] == "PIPE_014"

    def test_unreachable_catalog_aborts_fail_closed(self, monkeypatch):
        from infra.catalog_client import CatalogUnavailableError

        from pipelines.workers.fleet_revalidation.handler import revalidate_fleet

        self._stub_scan(monkeypatch, [self._pipeline_item("p1", ["s3-copy"])])

        def resolver(node_types, node_versions=None):
            raise CatalogUnavailableError("down")

        result = revalidate_fleet({}, table_name="t", catalog_resolver=resolver)
        assert result["catalog_unreachable"] is True
        assert result["valid"] == 0

    def test_deleted_pipelines_skipped(self, monkeypatch):
        from pipelines.workers.fleet_revalidation.handler import revalidate_fleet

        item = self._pipeline_item("p1", ["s3-copy"])
        item["status"] = "deleted"
        self._stub_scan(monkeypatch, [item])

        def resolver(node_types, node_versions=None):
            return {}, set(node_types)

        result = revalidate_fleet({}, table_name="t", catalog_resolver=resolver)
        assert result["total"] == 0


# ---------------------------------------------------------------------------
# Default video pipeline canary re-validates against the catalog
# ---------------------------------------------------------------------------


class TestDefaultVideoPipelineCanary:
    def test_default_video_template_revalidates(self):
        """The seeded default-video template body validates against a catalog
        containing exactly the node manifests shipped in extensions/nodes."""
        import json as _json
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[3]
        # The canonical template source lives under
        # extensions/templates/resources/{kind}s/{id}/{version}/ (the
        # PlatformTemplateSeeder bundles it from there at synth time via
        # TemplatesService.HYDRATED_PIPELINE_TEMPLATES). Validate the version
        # the seeder actually hydrates, resolved from that same constant.
        sys.path.insert(0, str(repo_root / "infra"))
        try:
            from constants import TemplatesService
        finally:
            sys.path.pop(0)
        hydrated_version = dict(TemplatesService.HYDRATED_PIPELINE_TEMPLATES)[
            "default-video-pipeline"
        ]
        body_path = resource_dir("default-video-pipeline", hydrated_version) / "body.json"
        body = _json.loads(body_path.read_text(encoding="utf-8"))

        nodes = [
            NodeConfig(
                instance_id=n["instanceId"],
                node_type=n["nodeType"],
                alias=n["alias"],
                category=n["category"],
                execution_pattern=n.get("executionPattern", "lambda"),
                position=n.get("position", {}),
                configuration=n.get("configuration", {}),
                retry_policy=None,
                version=n.get("version"),
            )
            for n in body["nodes"]
        ]
        edges = [
            EdgeConfig(
                id=e["id"],
                source=e["source"],
                source_handle=e.get("sourceHandle", "") or "",
                target=e["target"],
                target_handle=e.get("targetHandle", "") or "",
                data_type=e.get("dataType", "any"),
                is_primary=e.get("isPrimary", False),
            )
            for e in body["edges"]
        ]

        # Build the "catalog" from the on-disk node manifests — the same
        # source of truth the seed_catalog worker publishes. node_id comes
        # from the manifest body (directory names can differ, e.g.
        # video-media-info/ ships node_id=source-media-info).
        known_types = set()
        for p in (repo_root / "extensions" / "nodes").rglob("node-manifest.json"):
            node_id = _json.loads(p.read_text(encoding="utf-8")).get("node_id")
            if node_id:
                known_types.add(node_id)

        result = validate_pipeline_configuration(
            nodes,
            edges,
            "default-video-pipeline",
            known_node_types=known_types,
        )
        assert result.is_valid, [f"{e.code}: {e.message}" for e in result.errors]

    def test_default_video_waits_can_run_for_hours(self):
        """Every async wait in the shipped template can stay parked for hours.

        Regression guard for the outage where the pipeline died after 35
        minutes with ``States.HeartbeatTimeout``. The template configures
        ``timeout_seconds: 28800`` (8h) on its MediaConvert waits, but the SFN
        generator used to inject a 2100s (35 min) ``HeartbeatSeconds`` default,
        and that shorter window — not the configured timeout — governed how long
        an execution could actually run.

        Asserts on the *effective* limit (the heartbeat window when one is set,
        otherwise the timeout), so re-introducing a short default heartbeat fails
        here even though ``TimeoutSeconds`` would still read 8h.

        **Two kinds of wait, two different invariants.** The rule above holds
        for a wait whose completion is EXTERNAL (a MediaConvert job): nothing
        heartbeats it, so the heartbeat window is in practice the maximum
        runtime — which is exactly why a short default was an outage. An
        ``ecs_fargate`` node is the opposite: its container runs our own
        runtime adapter, which sends ``SendTaskHeartbeat`` every 60s for the
        whole task life, so the window bounds SILENCE, not runtime, and the
        runtime bound is ``TimeoutSeconds``. Holding those states to the
        external rule would force a multi-hour heartbeat window and give up the
        one thing the window buys here: failing promptly when a container never
        starts (image pull failure, capacity) instead of waiting out the full
        timeout. So for those the timeout carries the hours-long assertion, and
        the window is only required to be comfortably above the adapter's
        cadence.
        """
        import json as _json
        from pathlib import Path

        from domain.models import PipelineSettings
        from infra.sfn_generator import SfnDefinitionGenerator

        repo_root = Path(__file__).resolve().parents[3]
        sys.path.insert(0, str(repo_root / "infra"))
        try:
            from constants import TemplatesService
        finally:
            sys.path.pop(0)
        hydrated_version = dict(TemplatesService.HYDRATED_PIPELINE_TEMPLATES)[
            "default-video-pipeline"
        ]
        body = _json.loads(
            (resource_dir("default-video-pipeline", hydrated_version) / "body.json").read_text(
                encoding="utf-8"
            )
        )

        nodes = [
            NodeConfig(
                instance_id=n["instanceId"],
                node_type=n["nodeType"],
                alias=n["alias"],
                category=n["category"],
                execution_pattern=n.get("executionPattern", "lambda"),
                position=n.get("position", {}),
                configuration=n.get("configuration", {}),
                retry_policy=None,
                version=n.get("version"),
            )
            for n in body["nodes"]
        ]
        edges = [
            EdgeConfig(
                id=e["id"],
                source=e["source"],
                source_handle=e.get("sourceHandle", "") or "",
                target=e["target"],
                target_handle=e.get("targetHandle", "") or "",
                data_type=e.get("dataType", "any"),
                is_primary=e.get("isPrimary", False),
            )
            for e in body["edges"]
        ]

        asl = SfnDefinitionGenerator().generate(nodes, edges, PipelineSettings())

        # waitForTaskToken states can sit inside Parallel branches (wave fan-out).
        waits: dict[str, dict] = {}

        def _collect(states: dict, prefix: str = "") -> None:
            for name, state in states.items():
                if not isinstance(state, dict):
                    continue
                if str(state.get("Resource", "")).endswith(".waitForTaskToken"):
                    waits[prefix + name] = state
                for branch in state.get("Branches") or []:
                    _collect(branch.get("States", {}), prefix=f"{prefix}{name}/")

        _collect(asl["States"])

        assert waits, "expected the default video pipeline to contain async waits"

        # State names are node aliases, so the template tells us which waits are
        # self-heartbeating containers rather than external-completion waits.
        self_heartbeating = {
            n["alias"] for n in body["nodes"] if n.get("executionPattern") == "ecs_fargate"
        }
        assert self_heartbeating, (
            "expected the default video pipeline to contain an ecs_fargate node "
            "(the audio stem); if that changed, this split no longer applies"
        )

        two_hours = 2 * 60 * 60
        #: The container adapter heartbeats every 60s. A window under a few
        #: multiples of that would fail a healthy task on one throttled beat.
        min_container_heartbeat = 5 * 60
        for name, state in waits.items():
            timeout = state["TimeoutSeconds"]
            heartbeat = state.get("HeartbeatSeconds")
            if name.rsplit("/", 1)[-1] in self_heartbeating:
                # Runtime is bounded by the timeout; the window bounds silence.
                assert timeout >= two_hours, (
                    f"{name} has TimeoutSeconds={timeout}; a container transcode "
                    "must be allowed to run for hours"
                )
                assert heartbeat is None or heartbeat >= min_container_heartbeat, (
                    f"{name} has HeartbeatSeconds={heartbeat}, too close to the "
                    "adapter's 60s cadence — one throttled beat would fail a "
                    "healthy task"
                )
            else:
                effective = heartbeat if heartbeat is not None else timeout
                assert effective >= two_hours, (
                    f"{name} can only run {effective}s "
                    f"(TimeoutSeconds={timeout}, HeartbeatSeconds={heartbeat}); "
                    "a transcode wait must survive hours"
                )
            if heartbeat is not None:
                assert heartbeat < timeout, (
                    f"{name} has HeartbeatSeconds={heartbeat} >= "
                    f"TimeoutSeconds={timeout}; ASL rejects this"
                )
