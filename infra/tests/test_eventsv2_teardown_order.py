"""Every stack that subscribes to the EventsV2 bus is deleted before the bus.

An EventsV2 bus cannot be deleted while it has subscribers or event sources
(``DeleteEventBus`` fails with ``ResourceInUseException``), and CloudFormation then
leaves the bus behind if the stack is force-deleted. The consumer stacks learn the bus
ARN through SSM, which gives CloudFormation no dependency edge, so the only thing that
makes ``cdk destroy`` delete the consumers first is an explicit ``add_dependency`` in
``app.py``. A new service stack that forgets it would pass every other test and fail
only at teardown.

Works off the real synthesized app, like ``test_eventsv2_publish_grants``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_ssm_deploy_order import _dependency_closure, _synthesize_app

_BUS = "AWS::EventsV2::EventBus"
_ATTACHED = {"AWS::EventsV2::Subscriber", "AWS::EventsV2::EventSource"}


@pytest.fixture(scope="module")
def stacks(tmp_path_factory) -> dict[str, dict[str, Any]]:
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("eventsv2_teardown_order"))
    out = {}
    for name, artifact in manifest["artifacts"].items():
        if artifact["type"] != "aws:cloudformation:stack":
            continue
        template = json.loads((Path(outdir) / artifact["properties"]["templateFile"]).read_text())
        out[name] = {
            "dependencies": artifact.get("dependencies", []),
            "types": {r["Type"] for r in template.get("Resources", {}).values()},
        }
    return out


def test_one_stack_owns_the_bus(stacks):
    owners = [name for name, stack in stacks.items() if _BUS in stack["types"]]
    assert len(owners) == 1, f"expected exactly one stack owning the EventsV2 bus, got {owners}"


def test_every_stack_attached_to_the_bus_depends_on_its_owner(stacks):
    owner = next(name for name, stack in stacks.items() if _BUS in stack["types"])
    attached = sorted(
        name for name, stack in stacks.items() if name != owner and stack["types"] & _ATTACHED
    )
    assert attached, "no stack subscribes to the EventsV2 bus; the check would pass vacuously"
    missing = [name for name in attached if owner not in _dependency_closure(stacks, name)]
    assert not missing, (
        f"{missing} subscribe to the EventsV2 bus owned by {owner} without depending on it. "
        "Deleting the owner first fails with ResourceInUseException and, if the stack is "
        "force-deleted, leaves the bus behind. Add `<stack>.add_dependency(data_plane_stack)` "
        "in infra/app.py."
    )
