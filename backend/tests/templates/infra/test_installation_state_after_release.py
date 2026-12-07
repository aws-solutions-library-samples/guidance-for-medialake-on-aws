"""An upgrade that drops a resource leaves the installation ``installed``, not ``partial``.

``live-source-interviews`` 1.0.1 -> 1.1.0 drops a prompt. The upgrade job released it
(``update_status`` ``removed``) and landed every other row, yet the installation was
folded as ``partial``, because completeness only accepted the create and update
outcomes and the frozen plan carries the release row too.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from domain.installations import ConsumerRecord, Installation
from infra.installation_effects import write_installation

KEY = "package:pkg-a"


class _Installations:
    def __init__(self) -> None:
        self.written: list[Installation] = []

    def get_installation(self, tenant_id, plane, entry_id):
        return Installation(plane=plane, entry_id=entry_id, version="1.0.0", state="upgrading")

    def get_resources(self, tenant_id, keys):
        consumer = ConsumerRecord(logical_id="x", declared_range="^1.0.0", pinned_version="1.0.0")
        return {
            k: SimpleNamespace(
                consumers={KEY: consumer}, runtime_resource_id=f"rid-{k}", destination="prompts"
            )
            for k in keys
            if k != "prompt:dropped"
        }

    def put_installation(self, tenant_id, installation):
        self.written.append(installation)


def _job(release_status: str):
    rows = [
        {"resource_logical_id": "kept", "resource_key": "prompt:kept", "action": "upgrade"},
        {"resource_logical_id": "added", "resource_key": "prompt:added", "action": "create"},
        {"resource_logical_id": "dropped", "resource_key": "prompt:dropped", "action": "release"},
    ]
    return SimpleNamespace(
        job_id="j-1",
        tenant_id="t-1",
        kind="import",
        system_actor=None,
        run_parameters=SimpleNamespace(
            entry={"plane": "package", "entry_id": "pkg-a", "version": "1.1.0"},
            plan={"installation": KEY, "resources": rows},
            variables={},
            bindings={},
        ),
        resource_states={
            "kept": {"update_status": "updated"},
            "added": {"create_status": "created", "update_status": "added"},
            "dropped": {"update_status": release_status},
        },
    )


@pytest.mark.parametrize(
    ("release_status", "state"),
    [("removed", "installed"), ("orphaned", "installed"), ("failed", "partial")],
)
def test_a_released_row_counts_as_landed_only_when_the_release_succeeded(
    release_status: str, state: str
) -> None:
    installations = _Installations()
    write_installation(installations, _job(release_status))
    assert [(i.version, i.state) for i in installations.written] == [("1.1.0", state)]
