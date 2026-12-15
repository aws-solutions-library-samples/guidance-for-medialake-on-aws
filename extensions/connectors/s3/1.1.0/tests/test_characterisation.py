"""The 1.1.0 worker does exactly what the 1.0.0 worker did.

1.1.0 splits the single-file handler into one module per job. This test feeds the same
recorded events through both versions, with every boundary stubbed, and requires the same
returned values and errors, the same AWS and Asset Service calls in the same order, and the
same structured log and metric lines. ``characterisation/scenarios.py`` holds the events (one
scenario per case, 110 in all, covering every job in the dispatch table, the platform
commands, malformed input, EventsV2 publishing and the async checksum path) and
``characterisation/run_version.py`` runs one version in its own process, since both versions
use the same bare module names.

``characterisation/golden-digests.json`` is what 1.0.0 did (``make_golden.py``). It lets the
1.1.0 package prove itself when 1.0.0 is not on disk (the connector build copies one version
directory); when 1.0.0 is present the two are also compared in full, so a difference names
the call or log line.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.characterisation.make_golden import (
    ENVIRONMENT_FILE,
    PROFILES,
    digests,
    environment_fingerprint,
    run,
)
from tests.characterisation.scenarios import all_scenario_names

VERSION_ROOT = Path(__file__).resolve().parents[1]
OLD_ROOT = VERSION_ROOT.parent / "1.0.0"
GOLDEN = json.loads((Path(__file__).parent / "characterisation" / "golden-digests.json").read_text())

#: What each job in the dispatch table reports, so a scenario that stops reaching its job
#: (an event shape drifting into the "ignored" branch) fails here.
JOB_ACTIONS = {
    "object_ingest": {"ingest", "skipped"},
    "multipart_intake": {"ingest_part", "part_observed", "upload_aborted"},
    "delete_events": {"delete", "reappeared", "version_removed", "delete_marker"},
    "restore_events": {"restore_initiated", "restore_completed", "restore_expired"},
    "storage_class_events": {"storage_class_changed"},
    "tag_events": {"tags_synced"},
    "annotation_events": {"acl_updated", "annotation_removed", "annotation_ignored"},
    "restore_version_command": {"restore_version"},
    "tier_commands": {"restore_archived", "set_tier", "copy_class"},
}


@pytest.fixture(scope="module")
def new_docs() -> dict[str, dict]:
    return {p: run(VERSION_ROOT, p) for p in PROFILES}


@pytest.fixture(scope="module")
def old_docs() -> dict[str, dict]:
    if not (OLD_ROOT / "src" / "handler.py").is_file():
        pytest.skip("s3/1.0.0 is not on disk here; the golden digests stand in for it")
    return {p: run(OLD_ROOT, p) for p in PROFILES}


def test_the_golden_digests_cover_every_scenario():
    recorded = {name for names in GOLDEN.values() for name in names}
    assert recorded == set(all_scenario_names())


GOLDEN_ENVIRONMENT = json.loads(ENVIRONMENT_FILE.read_text())


@pytest.mark.parametrize("profile", PROFILES)
def test_1_1_0_reproduces_what_1_0_0_did(profile, new_docs):
    if environment_fingerprint() != GOLDEN_ENVIRONMENT:
        pytest.skip(
            "the golden digests were recorded on another interpreter or library versions "
            f"({GOLDEN_ENVIRONMENT}); the live 1.0.0 comparison runs in the repository suite"
        )
    got = digests(new_docs[profile])
    wrong = sorted(name for name, digest in got.items() if GOLDEN[profile].get(name) != digest)
    assert not wrong, f"1.1.0 behaves differently from 1.0.0 in: {wrong}"
    assert set(got) == set(GOLDEN[profile])


@pytest.mark.parametrize("profile", PROFILES)
def test_the_golden_digests_are_what_1_0_0_does(profile, old_docs):
    assert digests(old_docs[profile]) == GOLDEN[profile]


@pytest.mark.parametrize("profile", PROFILES)
def test_scenario_by_scenario_against_the_live_1_0_0(profile, new_docs, old_docs):
    old = {s["name"]: s for s in old_docs[profile]["scenarios"]}
    for scenario in new_docs[profile]["scenarios"]:
        assert scenario == old[scenario["name"]], scenario["name"]


def test_every_job_in_the_dispatch_table_is_exercised(new_docs):
    seen: set[str] = set()
    for doc in new_docs.values():
        for scenario in doc["scenarios"]:
            for key, value in scenario.items():
                if not key.startswith("record") or key.endswith(("_calls", "_log")):
                    continue
                results = (value.get("returned") or {}).get("results") or []
                seen.update(str(r.get("action")) for r in results if isinstance(r, dict))
    for job, actions in JOB_ACTIONS.items():
        assert actions & seen, f"no scenario reaches {job} (expected one of {sorted(actions)})"
    # every action a job can report that the scenarios are meant to pin
    assert {"ingest", "ingest_part", "upload_aborted", "delete", "reappeared", "version_removed"} <= seen
    assert {"copy_class", "set_tier", "restore_archived", "restore_version"} <= seen


def test_error_paths_are_part_of_the_comparison(new_docs):
    raised = {
        s[key]["raised"]
        for doc in new_docs.values()
        for s in doc["scenarios"]
        for key in s
        if key.startswith("record") and isinstance(s[key], dict) and "raised" in s[key]
    }
    assert {"AssetServiceIngestError", "RootNotAcceptingError", "JSONDecodeError"} <= raised
