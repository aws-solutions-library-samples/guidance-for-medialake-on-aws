"""Pure rules: placement, names, filters, settings, and the shipped template."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import scope
import yaml
from config import ConfigError, load_settings, settings_from

VERSION_ROOT = Path(__file__).resolve().parents[1]
PATH = {
    "entries": [
        {"id": "0", "name": "All Files"},
        {"id": "10", "name": "Marketing"},
        {"id": "11", "name": "Spring"},
    ]
}


def test_placement_leaves_out_the_root():
    placed = scope.placed_in(PATH)
    assert placed.ancestors == ("10", "11") and placed.parent_id == "11"
    assert placed.folder_path == "/Marketing/Spring"
    assert placed.display_path("a.mov") == "Marketing/Spring/a.mov"
    assert scope.placed_in(None).folder_path == "/" and scope.placed_in(None).parent_id == "0"


def test_covering_folder_honours_recursion():
    placed = scope.placed_in(PATH)
    assert scope.covering_ref(placed, {"10": {"config": {"recursive": True}}}) == "10"
    assert scope.covering_ref(placed, {"10": {"config": {"recursive": False}}}) is None
    assert scope.covering_ref(placed, {"11": {"config": {"recursive": False}}}) == "11"
    assert scope.covering_ref(placed, {"10": {}}) == "10"
    assert scope.covering_ref(placed, {"99": {}}) is None


def test_names_in_keys_are_safe_and_short():
    assert scope.safe_name("a/b\\c\x00.mov") == "a_b_c_.mov"
    assert scope.safe_name("...") == "file"
    long = scope.safe_name("é" * 300 + ".mov")
    assert len(long.encode()) <= scope.MAX_NAME_BYTES and long.endswith(".mov")
    # A copy's key is ``{fileId}/{name}``: no prefix (the landing bucket is the connector's own).
    assert scope.copy_key("7", "x/y.mov") == "7/x_y.mov"
    assert scope.copy_id("7", "v1") == "7-v1"


def test_the_originals_key_is_files_and_the_file_id():
    assert scope.original_key("100") == "files/100"


def test_file_id_of_a_failure_key():
    assert scope.file_id_of("77/a.mov") == "77"
    assert scope.file_id_of("77") == "77"
    assert scope.file_id_of("folder/9") is None


def test_filters_follow_the_s3_rules():
    f = scope.matches_filter
    assert f("a/b.mov", None) and f("a/b.mov", {"include": [], "exclude": []})
    assert f("a/b.mov", {"include": ["a/"]}) and not f("c/b.mov", {"include": ["a/"]})
    assert f("a/b.mov", {"include": ["*.mov"]}) and not f("a/b.MOV", {"include": ["*.mov"]})
    assert not f("a/b.tmp", {"include": ["a/"], "exclude": ["*.tmp"]})
    assert f("a/b.mov", {"include": ["  "], "exclude": [""]})  # blank rows match nothing


def test_settings_defaults_and_bounds():
    s = load_settings(json.dumps({"integrationId": "i"}))
    assert (s.ingest_mode, s.poll_interval_minutes, s.max_copy_runs) == ("poll", 1, 8)
    assert (s.box_calls_per_minute, s.deep_verify, s.on_source_delete) == (900, False, "keep")
    assert s.on_source_rename == "follow" and s.full_sync_schedule == "off"


@pytest.mark.parametrize(
    "bad",
    [
        {"integrationId": ""},
        {"maxCopyRuns": 1},
        {"boxCallsPerMinute": 5000},
        {"onSourceDelete": "purge"},
        {"include": "x"},
        {"deepVerify": "yes"},
        {"pollIntervalMinutes": 1.5},
    ],
)
def test_bad_settings_are_refused(bad):
    base = {"integrationId": "i"}
    with pytest.raises(ConfigError):
        load_settings(json.dumps({**base, **bad}))


def test_the_removed_copy_target_settings_are_ignored_not_read():
    # 2.0.0 has no destination settings; a leftover key in CONNECTOR_CONFIG changes nothing.
    settings = load_settings(
        json.dumps({"integrationId": "i", "destinationConnectorId": "c", "destinationPrefix": "p/"})
    )
    assert not hasattr(settings, "destination_connector_id")
    assert not hasattr(settings, "destination_prefix")


def test_missing_or_broken_config():
    for raw in (None, "", "{", "[]"):
        with pytest.raises(ConfigError):
            load_settings(raw)


# ----------------------------------------------------------------------------- template


def _template():
    return yaml.safe_load((VERSION_ROOT / "template.yaml").read_text())


def test_the_template_is_the_designed_declaration():
    template = _template()
    assert template["name"] == "box-connector" and template["version"] == VERSION_ROOT.name
    assert template["capabilities"] == [
        "poll", "browse", "sources", "sync", "cleanup", "stats", "notify"
    ]  # fmt: skip
    params = {p["name"]: p for p in template["parameters"]}
    assert set(params) == {
        "integrationId", "ingestMode",
        "pollIntervalMinutes", "reconcileIntervalMinutes", "include", "exclude",
        "onSourceDelete", "onSourceRename", "fullSyncSchedule", "maxCopyRuns",
        "boxCallsPerMinute", "deepVerify",
    }  # fmt: skip
    ref = params["integrationId"]
    assert ref["type"] == "integration_reference" and ref["provider"] == "box"
    assert template["immutable_parameters"] == ["integrationId"]
    # E21: the copy target is gone; the connector copies into a landing bucket of its own,
    # run by the published S3 package, and its source is Box.
    assert "copy_target" not in template
    assert template["breaking"] is True
    assert template["landing_bucket"] == {"ingest": {"connector": "s3", "version": "1.1.0"}}
    assert template["source_storage"] == {"provider": "box"}
    assert "setup" not in template and "setup" not in template["capabilities"]
    copy, report = template["resources"]["functions"]
    assert (report["name"], report["handler"], report["batch_size"]) == (
        "report",
        "report_handler.handler",
        1,
    )
    assert "concurrency_setting" not in report
    assert (VERSION_ROOT / "src" / "report_handler.py").exists()
    assert "REPORT_QUEUE_URL" in template["environment"]["required"]
    assert (copy["name"], copy["timeout_seconds"], copy["batch_size"]) == ("copy", 1800, 1)
    assert copy["memory_mb"] >= 1536 and copy["concurrency_setting"] == "maxCopyRuns"
    assert copy["handler"] == "copy_handler.handler"
    assert (VERSION_ROOT / "src" / "copy_handler.py").exists()
    # Webhook mode: the endpoint's profile and where its signing keys live, and the check
    # that the integration holds a key (and may manage webhooks) while the mode is webhook.
    assert template["webhook"] == {"profile": "box", "signing_keys_from": "integrationId"}
    assert [(c["parameter"], c["purpose"]) for c in template["integration_checks"]] == [
        ("integrationId", "read"),
        ("integrationId", "webhook_signing"),
    ]
    assert template["integration_checks"][1]["required_when"] == {
        "field": "ingestMode",
        "equals": "webhook",
    }
    optional = template["environment"]["optional"]
    assert "HOOKS_QUEUE_URL" in optional and "WEBHOOK_ENDPOINT_URL" in optional


def test_the_defaults_match_the_workers_defaults():
    template = _template()
    defaults = {p["name"]: p.get("default") for p in template["parameters"] if "default" in p}
    assert defaults["fullSyncSchedule"] == "off" and defaults["maxCopyRuns"] == 8
    assert defaults["pollIntervalMinutes"] == 1 and defaults["reconcileIntervalMinutes"] == 5
    assert defaults["boxCallsPerMinute"] == 900 and defaults["deepVerify"] is False
    assert {p["name"]: p["default"] for p in template["source_parameters"]} == {
        "importExisting": True,
        "recursive": True,
    }
    settings = load_settings(json.dumps({"integrationId": "i", **defaults}))
    assert settings.max_copy_runs == 8 and settings.full_sync_schedule == "off"


def test_the_template_names_every_environment_variable_the_worker_reads():
    env = _template()["environment"]["required"]
    for name in ("COPY_QUEUE_URL", "LANDING_BUCKET", "CONNECTOR_CONFIG"):
        assert name in env
    # The copy target's variables are gone from the template and from the code.
    assert "COPY_TARGET_BUCKET" not in env and "COPY_TARGET_PREFIX" not in env
    source = "\n".join(p.read_text() for p in (VERSION_ROOT / "src").glob("*.py"))
    assert "COPY_TARGET" not in source


# (The platform's own parser reading this template is tested in
# ``backend/tests/connectors/api/test_box_landing_end_to_end.py``.)


def test_release_record_and_build_script_exist():
    release = yaml.safe_load((VERSION_ROOT / "release.yaml").read_text())
    assert release["api_version"] == "medialake.release/v1"
    assert (VERSION_ROOT / "build.sh").stat().st_mode & 0o111
    assert 'CONNECTOR_TYPE="box"' in (VERSION_ROOT / "build.sh").read_text()


def test_the_call_limit_is_one_total_shared_by_every_container_that_can_run():
    s = settings_from({"integrationId": "i", "maxCopyRuns": 8})
    assert s.box_calls_per_minute == 900 and s.calls_per_container == 81  # 900 / (8 + 2 + 1)
    few = settings_from({"integrationId": "i", "maxCopyRuns": 100, "boxCallsPerMinute": 50})
    assert few.calls_per_container == 1  # never below one


def test_make_client_gives_the_limiter_the_containers_share():
    import handler

    settings = settings_from(
        {"integrationId": "share-int", "maxCopyRuns": 2, "boxCallsPerMinute": 500}
    )
    client = handler.make_client(
        type("P", (), {"box_token": lambda *_: "t", "forget_token": lambda *_: None})(), settings
    )
    assert client._limiter._cap == 100  # 500 / (2 + 2 + 1)


def test_the_report_functions_cap_is_the_one_the_call_split_counts():
    from config import REPORT_RUNS

    functions = {f["name"]: f for f in _template()["resources"]["functions"]}
    assert functions["report"]["concurrency"] == REPORT_RUNS
    assert "concurrency_setting" not in functions["report"]
