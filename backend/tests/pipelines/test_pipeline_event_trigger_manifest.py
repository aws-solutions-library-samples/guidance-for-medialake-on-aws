"""``pipeline-event-trigger`` — ``include_output`` is still offered, and still dead.

The node offers "Include Output", promising the source pipeline's output data in the trigger
payload. Nothing ever read it: the trigger worker writes the incoming event and nothing else,
so the checkbox is a lie in the UI.

It is not simply removed because ``learn-chain-by-event`` SETS it, and
the release tooling refuses a node minor that drops an input in use — where
"in use" means a shipped body sets it, not that code reads it.

The finding still stands: the option does nothing. Removing it properly means editing the
template that sets it and cutting a version that is allowed to drop an input — both of which
are authoring decisions. These tests therefore assert the state as it IS, and
:func:`test_include_output_is_still_read_by_nothing` keeps the reason visible so it cannot
quietly become folklore.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import subprocess

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
NODE = REPO_ROOT / "extensions/nodes/pipeline-event-trigger"


def _manifest(version: str) -> dict:
    return json.loads((NODE / version / "node-manifest.json").read_text())


def _parameter_names(version: str) -> set[str]:
    return {p["name"] for p in _manifest(version)["parameters"]}


def test_it_offers_the_three_parameters() -> None:
    expected = {"source_pipeline_id", "event_type", "include_output"}
    assert _parameter_names("1.0.0") == expected


def test_it_does_not_claim_to_remove_anything() -> None:
    """A minor that dropped an input would be refused by the release guard.

    If a future version legitimately drops ``include_output``, it has to say so here AND the
    bodies that set it have to stop — see the module docstring.
    """
    migration = _manifest("1.0.0").get("migration_from") or {}
    assert not migration.get("remove_fields"), (
        "the release tooling refuses a node minor that drops an input in use"
    )


def test_include_output_is_still_read_by_nothing() -> None:
    """The option is inert: no tracked source file outside the manifests consumes it.

    This is the whole basis for calling it dead. If someone implements it, this fails and the
    docstring above stops being true — which is the point: the claim is checked, not asserted
    once in prose and left to rot.

    Scoped through ``git grep`` over TRACKED files rather than an rglob over the worktree. The
    filesystem walk cost 157 s and read every file under four roots, which is both slow enough
    to destabilise the suite it sits in and wrong in kind — vendored dependencies use the same
    identifier for an unrelated boto3 kwarg, and the only thing that makes them irrelevant is
    that they are not ours. "Tracked" says that directly.
    """
    result = subprocess.run(
        [
            "git",
            "grep",
            "-l",
            "-E",
            r"include_output|includeOutput",
            "--",
            "backend/src",
            "frontend/src",
            "extensions/nodes",
            "layers",
            ":(exclude)*node-manifest.json",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # git grep exits 1 with no output when there are no matches, which is the pass case.
    readers = [line for line in result.stdout.split("\n") if line.strip()]
    assert not readers, (
        "include_output now has consumers, so it is no longer dead — update this module's "
        f"docstring: {readers}"
    )


def test_its_event_types_are_all_subject_bearing() -> None:
    """Every offered event carries asset_ids (Started joined Completed/Failed)."""
    from domain import events

    event_type = next(p for p in _manifest("1.0.0")["parameters"] if p["name"] == "event_type")
    offered = {o["value"] for o in event_type["options"]}
    assert offered == {"ExecutionStarted", "ExecutionCompleted", "ExecutionFailed"}
    for name in offered:
        fields = {f.name for f in dataclasses.fields(getattr(events, name))}
        assert {"asset_ids", "correlation_id"} <= fields, name
