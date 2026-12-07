"""Replica cleanup through the location agent."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from models.runtime.state.entities import ArtifactReplica, ReplicaImage
from models.runtime.state.enums import ArtifactReplicaStatus as RS
from models.runtime.state.enums import ModelStatus, VersionStatus

from .. import state_builders as b
from .support import World
from .test_deploy_model import cmd, ready

LOC = "loc-a"
D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64


class FakeRemote:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []
        self.empty = True

    def location(self, location_id: str) -> Any:  # pragma: no cover - not routed here
        raise AssertionError(location_id)

    def delete_replica(self, location_id: str, prefix: str, digests: list[str]) -> dict[str, Any]:
        self.calls.append((location_id, prefix, digests))
        if self.empty:
            return {"empty": True, "removedObjects": 3, "removedImages": len(digests)}
        return {"empty": False, "imagesLeft": digests}


def _replica(m, version: str, digest: str) -> ArtifactReplica:  # noqa: ANN001
    return ArtifactReplica(
        installation_id=m.installation_id,
        version=version,
        profile=b.PROFILE,
        location_id=LOC,
        bucket="loc-artifacts",
        prefix=f"models/{m.installation_id}/{version}/bundles/sha256/{'a' * 64}/",
        images={b.FAKE_IMAGE_KEY: ReplicaImage(ref=f"ml-dev-modelctl-images@{digest}")},
        status=RS.READY,
    )


def _setup(world: World) -> tuple[Any, FakeRemote]:
    m, d, _ = ready(world)
    remote = FakeRemote()
    world.dispatcher._remote = remote  # noqa: SLF001 - the test seam for remote drivers
    world.table.put_replica(_replica(m, b.VERSION, D1), expected_status=None)
    return m, remote


def test_uninstall_deletes_the_replica_through_the_agent(world: World) -> None:
    m, remote = _setup(world)
    world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    ((loc, prefix, digests),) = remote.calls
    assert loc == LOC and prefix.endswith("/") and digests == [D1]
    (replica,) = world.table.read_model(m.installation_id).replicas
    assert replica.status == RS.REMOVED
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.REMOVED
    assert world.audit.of("ModelReplicaRemoved")


def test_an_unverified_replica_cleanup_keeps_the_version_and_reconcile_retries(
    world: World,
) -> None:
    m, remote = _setup(world)
    remote.empty = False
    world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    part = world.table.read_model(m.installation_id)
    (replica,) = part.replicas
    assert replica.status == RS.CLEANUP_PENDING and replica.deadline_at is not None
    assert {v.status for v in part.versions} == {VersionStatus.REMOVING}
    assert part.model.aggregate_status == ModelStatus.REMOVING  # source item still held

    remote.empty = True
    world.clock.now = b.NOW + timedelta(hours=2)
    world.reconciler.run()
    part = world.table.read_model(m.installation_id)
    assert part.replicas[0].status == RS.REMOVED
    assert part.model.aggregate_status == ModelStatus.REMOVED
    assert len(remote.calls) >= 2  # idempotent: the uninstall itself may try twice


def test_an_image_another_version_still_uses_in_the_location_is_kept(world: World) -> None:
    m, remote = _setup(world)
    # The next version shares in the same location; deleting the old one must keep it.
    world.table.put_replica(_replica(m, "1.1.0", D1), expected_status=None)
    world.dispatcher._delete_replicas(  # noqa: SLF001
        world.table.read_model(m.installation_id).replicas, b.VERSION
    )
    ((_, _, digests),) = remote.calls
    assert digests == []
