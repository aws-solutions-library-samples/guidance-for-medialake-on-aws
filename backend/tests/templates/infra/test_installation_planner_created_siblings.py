"""An upgrade can compare a resource that references a sibling the same upgrade adds.

``live-source-interviews`` 1.0.1 → 1.1.0 adds a prompt and repoints the upgraded
pipeline at it. The target render for the comparison had no runtime id for the new
prompt, raised ``UnresolvedResourceReferenceError`` and refused the pipeline, which
blocked the whole upgrade, although the executor creates the prompt first and renders
the update with its real id. The comparison now renders a stand-in for it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from domain.installations import InstalledResourceRecord
from domain.resolution import Action, Intent, ResourceResolution
from infra.destinations import Actor
from infra.installation_planner import (
    InstallationPlanner,
    created_sibling_placeholder,
)


def _planned(lid: str, kind: str, destination: str, source: str, level: int):
    return SimpleNamespace(
        resource_logical_id=lid,
        kind=kind,
        destination=destination,
        variant=None,
        source_resource_id=source,
        level=level,
        depends_on=(),
    )


def test_a_created_sibling_renders_as_a_stand_in_and_an_installed_one_as_its_id(
    monkeypatch,
) -> None:
    captured = {}

    class _Captured(Exception):
        pass

    class _Reconciler:
        def plan_resource(self, **kwargs):
            # Only the render basis is under test; stop before the rest of the plan.
            captured["basis"] = kwargs["target_basis"]
            raise _Captured

    monkeypatch.setattr(InstallationPlanner, "_reconciler", property(lambda self: _Reconciler()))
    planner = InstallationPlanner(
        catalog=None, imports=None, installations=None, artifacts=None, destinations=None
    )
    plan = SimpleNamespace(
        resources=[
            _planned("prompt.new", "prompt", "prompts", "new-prompt", 0),
            _planned("prompt.kept", "prompt", "prompts", "kept-prompt", 0),
            _planned("pipeline.p", "pipeline", "pipelines", "p-pipeline", 1),
        ],
        variables=(),
        bindings=(),
        levels=(("prompt.new", "prompt.kept"), ("pipeline.p",)),
        entry=SimpleNamespace(version="1.1.0"),
    )
    resolution = SimpleNamespace(
        resources=[
            ResourceResolution(
                kind="prompt",
                resource_ref="new-prompt",
                resource_key="prompt:new-prompt",
                action=Action.CREATE,
                logical_id="prompt.new",
                to_version="1.0.0",
            ),
            ResourceResolution(
                kind="prompt",
                resource_ref="kept-prompt",
                resource_key="prompt:kept-prompt",
                action=Action.ADOPT,
                logical_id="prompt.kept",
                to_version="1.0.0",
            ),
            ResourceResolution(
                kind="pipeline",
                resource_ref="p-pipeline",
                resource_key="pipeline:p-pipeline",
                action=Action.UPGRADE,
                logical_id="pipeline.p",
                from_version="1.0.1",
                to_version="1.1.0",
            ),
        ]
    )

    def _record(key: str, ref: str, kind: str, destination: str, rid: str, version: str):
        return InstalledResourceRecord(
            resource_key=key,
            kind=kind,
            resource_ref=ref,
            destination=destination,
            runtime_resource_id=rid,
            version=version,
            state="live",
        )

    installed = {
        "prompt:kept-prompt": _record(
            "prompt:kept-prompt", "kept-prompt", "prompt", "prompts", "01KEPT", "1.0.0"
        ),
        "pipeline:p-pipeline": _record(
            "pipeline:p-pipeline", "p-pipeline", "pipeline", "pipelines", "pipe-1", "1.0.1"
        ),
    }

    with pytest.raises(_Captured):
        planner._update_plan(
            tenant_id="t-1",
            actor=Actor.for_user("t-1", "u-1"),
            intent=Intent.UPGRADE,
            plan=plan,
            installation=SimpleNamespace(resources={}, version="1.0.1", last_job_id="j-0"),
            resolution=resolution,
            installed=installed,
            variables={},
            bindings={},
        )

    assert captured["basis"].sibling_runtime_ids == {
        "prompt.new": created_sibling_placeholder("prompt.new"),
        "prompt.kept": "01KEPT",
        "pipeline.p": "pipe-1",
    }
