"""The TAMS Default Pipelines package as a unit (decision 35).

``test_shipped_content_is_importable.py`` checks each release on its own. This file owns the
claims the package makes about its two pipelines together: which events start them, in what
order, which event fields reach the nodes, how the entry branch routes, the batch setting the
Default TAMS Pipeline ships with, and that nothing installs it by default.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests._support.node_manifests import REPO_ROOT, hydrated_pipelines
from tests.shipped_templates import packages_root, resource_dir

PACKAGE_ID = "tams-default-pipelines"
DEFAULT = "default-tams-pipeline"
WEBHOOK = "tams-webhook-pipeline"
VERSION = "1.0.0"

#: The params each node reads from its input (``_required`` / ``params.get`` in its handler).
NODE_PARAMS = {
    "live-source-timeline": {
        "connector_id",
        "source_ref",
        "asset_id",
        "head",
        "report_interval",
        "idle_kind",
        "reprocess_from",
        "tams_event_type",
    },
    "derived-source-purge": {"asset_id", "connector_id", "source_asset_id", "connector_type"},
    "source-renditions-refresh": {"connector_id", "source_ref", "asset_id"},
    "live-source-availability": {"connector_id", "source_ref", "asset_id", "available_from"},
}


def _load_by_path(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_EVENT_PARAMS = _load_by_path(
    "_pipelines_event_params_for_tams_tests",
    REPO_ROOT / "backend" / "src" / "pipelines" / "domain" / "event_params.py",
)
_PATTERNS = _load_by_path(
    "_pipelines_trigger_patterns_for_tams_tests",
    REPO_ROOT / "backend" / "src" / "pipelines" / "domain" / "trigger_provisioner.py",
)


def _body(template_id: str) -> dict[str, Any]:
    return json.loads((resource_dir(template_id, VERSION) / "body.json").read_text())


def _nodes(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["instanceId"]: n for n in body["nodes"]}


def _triggers(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [n for n in body["nodes"] if n["category"] == "trigger"]


def _by_type(body: dict[str, Any], node_type: str) -> dict[str, Any]:
    (node,) = [n for n in body["nodes"] if n["nodeType"] == node_type]
    return node


def _targets(body: dict[str, Any], source: str, handle: str) -> list[str]:
    return [
        e["target"] for e in body["edges"] if e["source"] == source and e["sourceHandle"] == handle
    ]


def _merged_params(body: dict[str, Any]) -> dict[str, str]:
    return _EVENT_PARAMS.merge_event_params(
        (t["alias"], t.get("eventParams")) for t in _triggers(body)
    )


@pytest.fixture(scope="module")
def package() -> dict[str, Any]:
    return yaml.safe_load((packages_root() / PACKAGE_ID / VERSION / "manifest.yaml").read_text())


def test_package_is_named_and_lists_both_pipelines(package):
    assert package["metadata"]["package_id"] == PACKAGE_ID
    assert package["metadata"]["name"] == "TAMS Default Pipelines"
    refs = {r["resource_ref"]: r["version_range"] for r in package["spec"]["resources"]}
    assert refs == {DEFAULT: "^1.0.0", WEBHOOK: "^1.0.0"}
    assert package["spec"]["import_policy"]["activation"] == "none"


def test_nothing_hydrates_the_package_or_its_pipelines(package):
    assert "hydration" not in package["spec"]
    for template_id in (DEFAULT, WEBHOOK):
        manifest = yaml.safe_load(
            (resource_dir(template_id, VERSION) / "manifest.yaml").read_text()
        )
        assert not (manifest["spec"].get("hydration") or {}).get("platform"), template_id
    hydrated = {template_id for template_id, _ in hydrated_pipelines()}
    assert not hydrated & {DEFAULT, WEBHOOK}


def test_default_pipeline_triggers_and_their_order():
    triggers = {t["alias"]: t for t in _triggers(_body(DEFAULT))}
    assert set(triggers) == {"segments", "idle", "purged"}

    segments = triggers["segments"]["configuration"]
    assert segments["event_types"] == ["TamsFlowSegmentsAdded"]
    assert segments["detail_filter"] == {"provider": ["tams"], "head_moved": [True]}
    assert segments["ordered"] is True and segments["supersede_waiting"] is True

    idle = triggers["idle"]["configuration"]
    assert idle["event_types"] == ["TamsSourceIdle"]
    assert idle["detail_filter"] == {"provider": ["tams"]}
    assert idle["ordered"] is True and not idle.get("supersede_waiting")

    purged = triggers["purged"]
    assert purged["nodeType"] == "service-event-trigger"
    cfg = purged["configuration"]
    assert cfg["service"] == "media-lake.assets"
    assert cfg["event_types"] == ["AssetPermanentlyDeleted"]
    # `exists` would match every TAMS purge: the publisher writes "" for no source asset.
    assert cfg["detail_filter"] == {
        "connector_type": ["tams"],
        "source_asset_id": [{"anything-but": [""]}],
    }
    assert not cfg.get("ordered")


def test_webhook_pipeline_triggers_and_their_order():
    triggers = {t["alias"]: t["configuration"] for t in _triggers(_body(WEBHOOK))}
    assert set(triggers) == {"catalogue", "segments_deleted"}
    assert set(triggers["catalogue"]["event_types"]) == {
        "TamsFlowCreated",
        "TamsFlowUpdated",
        "TamsFlowDeleted",
        "TamsSourceCreated",
        "TamsSourceUpdated",
        "TamsSourceDeleted",
        "TamsSourceWatched",
        "TamsRenditionsRefreshDue",
    }
    assert triggers["catalogue"]["detail_filter"] == {"provider": ["tams"]}
    assert triggers["segments_deleted"]["event_types"] == ["TamsFlowSegmentsDeleted"]
    assert triggers["segments_deleted"]["detail_filter"] == {
        "provider": ["tams"],
        "available_from_moved": [True],
    }
    for cfg in triggers.values():
        assert cfg["ordered"] is True and cfg["supersede_waiting"] is True


@pytest.mark.parametrize("template_id", [DEFAULT, WEBHOOK])
def test_rules_keep_the_tenant_and_the_filters(template_id):
    for trigger in _triggers(_body(template_id)):
        cfg = trigger["configuration"]
        build = (
            _PATTERNS.build_connector_event_pattern
            if trigger["nodeType"] == "connector-event-trigger"
            else _PATTERNS.build_service_event_pattern
        )
        pattern = build("t-1", cfg)
        assert pattern["detail"]["tenant_id"] == ["t-1"]
        assert pattern["detail-type"] == cfg["event_types"]
        for key, value in cfg["detail_filter"].items():
            assert pattern["detail"][key] == value


@pytest.mark.parametrize("template_id", [DEFAULT, WEBHOOK])
def test_every_param_a_node_reads_is_declared(template_id):
    body = _body(template_id)
    merged = _merged_params(body)  # refuses a name read from two paths, or more than 32
    for node in body["nodes"]:
        for name in NODE_PARAMS.get(node["nodeType"], set()):
            assert name in merged, f"{template_id}: {node['nodeType']} reads {name!r}"
            assert merged[name] == name


@pytest.mark.parametrize(
    ("template_id", "branch_id", "value", "branch_target", "default_target"),
    [
        (
            DEFAULT,
            "purge",
            "media-lake.assets/AssetPermanentlyDeleted",
            "derived-source-purge",
            "live-source-timeline",
        ),
        (
            WEBHOOK,
            "availability",
            "media-lake.connectors/TamsFlowSegmentsDeleted",
            "live-source-availability",
            "source-renditions-refresh",
        ),
    ],
)
def test_the_entry_branch_routes_on_the_trigger(
    template_id, branch_id, value, branch_target, default_target
):
    body = _body(template_id)
    nodes = _nodes(body)
    entries = {e["target"] for e in body["edges"] if nodes[e["source"]]["category"] == "trigger"}
    assert len(entries) == 1
    (route_id,) = entries
    route = nodes[route_id]
    assert route["nodeType"] == "conditional-branch"
    (rule,) = route["configuration"]["branches"]
    assert (rule["id"], rule["field"], rule["operator"], rule["value"]) == (
        branch_id,
        "origin.triggeredBy",
        "eq",
        value,
    )
    for trigger in _triggers(body):
        assert _targets(body, trigger["instanceId"], "trigger") == [route_id]
    (on_branch,) = _targets(body, route_id, f"branch_{branch_id}")
    (on_default,) = _targets(body, route_id, "default")
    assert nodes[on_branch]["nodeType"] == branch_target
    assert nodes[on_default]["nodeType"] == default_target


def test_default_pipeline_media_path_and_batch_setting():
    """timeline → write → attach, with no branch between them.

    A ``conditional-branch`` must connect its ``default`` handle (PIPE_012), and "no
    write-back" or "nothing covered" has nowhere to go, so the nodes decide: write skips an
    asset without write-back (``skipped: no_write_back``, no store request) and attach
    registers nothing when no range is covered.
    """
    body = _body(DEFAULT)
    timeline = _by_type(body, "live-source-timeline")
    write = _by_type(body, "derived-source-write")
    attach = _by_type(body, "derived-source-attach")

    assert _targets(body, timeline["instanceId"], "timeline") == [write["instanceId"]]
    assert _targets(body, write["instanceId"], "written") == [attach["instanceId"]]

    # Decision 35: the shipped default appends on every run.
    assert write["configuration"]["appendBatchSegments"] == 1


def test_retry_policies_follow_the_design():
    default = {n["nodeType"]: n["retryPolicy"] for n in _body(DEFAULT)["nodes"]}
    assert default["live-source-timeline"]["max_attempts"] == 3
    assert default["derived-source-attach"]["max_attempts"] == 3
    # Step retries are at most 5 (PIPE_037): about two hours of write retries is 5 from
    # 60 s, tripling, and the purge's two-hour window is 5 retries 1440 s apart.
    assert default["derived-source-write"] == {
        "max_attempts": 5,
        "interval_seconds": 60,
        "backoff_rate": 3.0,
    }
    assert default["derived-source-purge"]["max_attempts"] == 5
    webhook = {n["nodeType"]: n["retryPolicy"] for n in _body(WEBHOOK)["nodes"]}
    assert webhook["source-renditions-refresh"]["max_attempts"] == 3
    assert webhook["live-source-availability"]["max_attempts"] == 3
