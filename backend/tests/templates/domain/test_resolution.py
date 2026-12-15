"""Unit tests for domain.resolution — create / adopt / upgrade / release / blocked."""

from __future__ import annotations

import pytest
from domain.errors import InstallBlockedError, InvalidManifestError
from domain.resolution import (
    Action,
    BlockReason,
    Compatibility,
    Consumer,
    EntryRelease,
    InstalledResource,
    Intent,
    RequestedResource,
    ResolutionInput,
    ResourceScope,
    ResourceState,
    resolve,
)

A = "package:a"
B = "package:b"
C = "package:c"
SCHEMA_KEY = "schema:interview"
VERSIONS = {"interview": ["1.0.0", "1.1.0", "1.2.0", "2.0.0", "2.1.0"]}


def _req(range_: str = "^1.0.0", pinned: str = "1.0.0", **kw) -> RequestedResource:
    return RequestedResource(
        logical_id=kw.pop("logical_id", "schema.interview"),
        kind=kw.pop("kind", "schema"),
        resource_ref=kw.pop("resource_ref", "interview"),
        declared_range=range_,
        pinned_version=pinned,
        **kw,
    )


def _consumer(installation: str, range_: str = "^1.0.0", pinned: str = "1.0.0") -> Consumer:
    return Consumer(installation, "schema.interview", range_, pinned)


def _installed(version: str, *consumers: Consumer, **kw) -> dict[str, InstalledResource]:
    inst = InstalledResource(
        kind=kw.pop("kind", "schema"),
        resource_ref="interview",
        version=version,
        consumers=consumers,
        **kw,
    )
    return {inst.key: inst}


def _resolve(*requested, installed=None, intent=Intent.INSTALL, installation=B, **kw):
    return resolve(
        ResolutionInput(
            installation=installation,
            intent=intent,
            requested=list(requested),
            installed=installed or {},
            published=kw.pop("published", VERSIONS),
            **kw,
        )
    )


def _only(resolution):
    assert len(resolution.resources) == 1, resolution.resources
    return resolution.resources[0]


# ---------------------------------------------------------------------------
# create / adopt
# ---------------------------------------------------------------------------


def test_nothing_installed_creates_at_the_pinned_version() -> None:
    row = _only(_resolve(_req(pinned="1.1.0")))
    assert (row.action, row.from_version, row.to_version) == (Action.CREATE, None, "1.1.0")
    assert row.impacts[0].compatibility is Compatibility.PINNED


def test_create_falls_back_to_highest_in_range_when_the_pin_is_not_published() -> None:
    row = _only(_resolve(_req(pinned="1.9.9")))
    assert row.to_version == "1.2.0"
    assert row.impacts[0].compatibility is Compatibility.DECLARED


def test_second_package_adopts_the_existing_copy_instead_of_colliding() -> None:
    res = _resolve(_req(pinned="1.2.0"), installed=_installed("1.0.0", _consumer(A)))
    row = _only(res)
    assert row.action is Action.ADOPT
    assert row.to_version == "1.0.0"  # no churn: 1.0.0 satisfies ^1.0.0
    assert {i.installation: i.compatibility for i in row.impacts} == {
        A: Compatibility.PINNED,
        B: Compatibility.DECLARED,  # B was published against 1.2.0
    }
    assert res.executable


# ---------------------------------------------------------------------------
# upgrade within every consumer's range
# ---------------------------------------------------------------------------


def test_minimum_not_met_upgrades_when_every_consumer_accepts() -> None:
    row = _only(_resolve(_req("^1.2.0", "1.2.0"), installed=_installed("1.0.0", _consumer(A))))
    assert (row.action, row.from_version, row.to_version) == (Action.UPGRADE, "1.0.0", "1.2.0")
    assert {i.installation for i in row.impacts} == {A, B}


def test_upgrade_target_respects_a_narrower_consumer_range() -> None:
    # B wants >=1.1.0 and was pinned at 1.2.0; A only accepts ~1.1.0 (<1.2.0).
    installed = _installed("1.0.0", _consumer(A, "~1.1.0", "1.1.0"))
    row = _only(_resolve(_req("^1.1.0", "1.2.0"), installed=installed))
    assert (row.action, row.to_version) == (Action.UPGRADE, "1.1.0")


# ---------------------------------------------------------------------------
# blocked
# ---------------------------------------------------------------------------


def test_incompatible_consumer_blocks_and_names_the_upgrade_that_clears_it() -> None:
    installed = _installed("1.2.0", _consumer(A, "^1.0.0", "1.2.0"))
    releases = {
        A: [
            EntryRelease("1.0.0", {"interview": "^1.0.0"}),
            EntryRelease("1.3.0", {"interview": "^2.0.0"}),
        ]
    }
    res = _resolve(_req("^2.0.0", "2.1.0"), installed=installed, entry_releases=releases)
    row = _only(res)
    assert row.action is Action.BLOCKED
    assert row.blocker.reason is BlockReason.INCOMPATIBLE_CONSUMER
    assert row.blocker.blocking == (A,)
    assert [(r.installation, r.upgrade_to) for r in row.blocker.remedies] == [(A, "1.3.0")]
    assert "2.1.0" in row.blocker.message
    assert not res.executable


def test_blocker_says_when_no_release_of_the_consumer_can_clear_it() -> None:
    installed = _installed("1.2.0", _consumer(A))
    releases = {A: [EntryRelease("1.0.0", {"interview": "^1.0.0"})]}
    row = _only(_resolve(_req("^2.0.0", "2.0.0"), installed=installed, entry_releases=releases))
    assert [(r.installation, r.upgrade_to) for r in row.blocker.remedies] == [(A, None)]


def test_a_consumer_release_that_drops_the_resource_also_clears_the_block() -> None:
    installed = _installed("1.2.0", _consumer(A))
    releases = {A: [EntryRelease("1.0.0", {"interview": "^1.0.0"}), EntryRelease("2.0.0", {})]}
    row = _only(_resolve(_req("^2.0.0", "2.0.0"), installed=installed, entry_releases=releases))
    assert row.blocker.remedies[0].upgrade_to == "2.0.0"


def test_reported_blockers_are_the_smallest_set() -> None:
    # B wants ^1.1.0. A accepts only ~1.1.0, C accepts only ^1.2.0... no common version,
    # but choosing 1.2.0 is refused by A alone and 1.1.0 by C alone. Ties keep the highest.
    installed = _installed(
        "1.0.0", _consumer(A, "~1.1.0", "1.1.0"), _consumer(C, ">=1.2.0 <2.0.0", "1.2.0")
    )
    row = _only(_resolve(_req("^1.1.0", "1.2.0"), installed=installed))
    assert row.blocker.reason is BlockReason.INCOMPATIBLE_CONSUMER
    assert row.blocker.blocking == (A,)
    assert "1.2.0" in row.blocker.message


def test_installed_too_new_never_downgrades() -> None:
    installed = _installed("2.0.0", _consumer(A, "^2.0.0", "2.0.0"))
    releases = {
        B: [
            EntryRelease("1.0.0", {"interview": "^1.0.0"}),
            EntryRelease("1.4.0", {"interview": ">=1.0.0 <3.0.0"}),
        ]
    }
    row = _only(_resolve(_req("^1.0.0"), installed=installed, entry_releases=releases))
    assert row.blocker.reason is BlockReason.INSTALLED_TOO_NEW
    assert [(r.installation, r.upgrade_to) for r in row.blocker.remedies] == [(B, "1.4.0")]


def test_no_published_version_in_range_blocks() -> None:
    row = _only(_resolve(_req("^3.0.0", "3.0.0")))
    assert row.blocker.reason is BlockReason.NO_PUBLISHED_VERSION


def test_platform_managed_resource_is_adopted_in_range_and_blocks_outside_it() -> None:
    installed = _installed("1.0.0", scope=ResourceScope.PLATFORM)
    assert _only(_resolve(_req(), installed=installed)).action is Action.ADOPT
    row = _only(_resolve(_req("^1.2.0", "1.2.0"), installed=installed))
    assert row.blocker.reason is BlockReason.PLATFORM_MANAGED


def test_the_platform_deploy_upgrades_a_platform_managed_resource() -> None:
    """ "Upgraded on deploy only" needs the deploy to be able to. It plans through this
    resolver, so without the flag a platform view shipped at 1.0.0 was blocked on every
    later deploy as PLATFORM_MANAGED — by the very caller the message names."""
    installed = _installed("1.0.0", _consumer(A), scope=ResourceScope.PLATFORM)
    row = _only(
        _resolve(
            _req("^1.2.0", "1.2.0"),
            installed=installed,
            intent=Intent.UPGRADE,
            installation=A,
            platform_deploy=True,
        )
    )
    assert (row.action, row.from_version, row.to_version) == (Action.UPGRADE, "1.0.0", "1.2.0")


def test_the_platform_deploy_still_honours_other_consumers_and_never_downgrades() -> None:
    # A tenant package adopted the platform copy under ~1.0.0: the deploy may not move it
    # past what that package declared it works with.
    held = _installed(
        "1.0.0", _consumer(A), _consumer(C, "~1.0.0", "1.0.0"), scope=ResourceScope.PLATFORM
    )
    row = _only(
        _resolve(
            _req("^1.2.0", "1.2.0"),
            installed=held,
            intent=Intent.UPGRADE,
            installation=A,
            platform_deploy=True,
        )
    )
    assert row.blocker.reason is BlockReason.INCOMPATIBLE_CONSUMER
    assert row.blocker.blocking == (C,)

    newer = _installed("2.1.0", _consumer(A), scope=ResourceScope.PLATFORM)
    row = _only(
        _resolve(
            _req(), installed=newer, intent=Intent.UPGRADE, installation=A, platform_deploy=True
        )
    )
    assert row.blocker.reason is BlockReason.INSTALLED_TOO_NEW


def test_foreign_holder_of_the_identity_blocks_at_preview() -> None:
    row = _only(_resolve(_req(), foreign_holders={SCHEMA_KEY: "schema 'entity.interview'"}))
    assert row.blocker.reason is BlockReason.UNMANAGED_CONFLICT
    assert "entity.interview" in row.blocker.message


def test_retained_resource_blocks_as_unmanaged() -> None:
    row = _only(_resolve(_req(), installed=_installed("1.0.0", state=ResourceState.RETAINED)))
    assert row.blocker.reason is BlockReason.UNMANAGED_CONFLICT


def test_lease_held_by_another_job_is_busy_but_our_own_lease_is_a_retry() -> None:
    pending = _installed("1.0.0", state=ResourceState.PENDING, lease_job_id="job-1")
    busy = _only(_resolve(_req(), installed=pending, job_id="job-2"))
    assert busy.blocker.reason is BlockReason.RESOURCE_BUSY
    retry = _only(_resolve(_req(), installed=pending, job_id="job-1"))
    assert (retry.action, retry.to_version) == (Action.CREATE, "1.0.0")


def test_pending_without_a_lease_is_busy() -> None:
    row = _only(_resolve(_req(), installed=_installed("1.0.0", state=ResourceState.PENDING)))
    assert row.blocker.reason is BlockReason.RESOURCE_BUSY


def test_private_instance_of_an_identity_kind_is_refused() -> None:
    row = _only(_resolve(_req(private=True)))
    assert row.blocker.reason is BlockReason.PRIVATE_NOT_ALLOWED


def test_private_instance_ignores_the_shared_copy_and_its_consumers() -> None:
    shared = _installed("1.0.0", _consumer(A), kind="pipeline")
    row = _only(_resolve(_req("^1.2.0", "1.2.0", kind="pipeline", private=True), installed=shared))
    assert (row.action, row.resource_key) == (Action.CREATE, "pipeline:interview#package:b")


# ---------------------------------------------------------------------------
# atomicity
# ---------------------------------------------------------------------------


def test_one_blocked_resource_makes_the_whole_install_non_executable() -> None:
    res = _resolve(
        _req(),
        _req("^3.0.0", "3.0.0", logical_id="prompt.x", kind="prompt", resource_ref="x"),
        published={**VERSIONS, "x": ["1.0.0"]},
    )
    assert [r.action for r in res.resources] == [Action.CREATE, Action.BLOCKED]
    assert not res.executable
    with pytest.raises(InstallBlockedError) as exc:
        res.assert_executable()
    assert exc.value.error_code == "TEMPLATE-033"
    assert exc.value.blockers[0]["resource_ref"] == "x"


def test_a_shared_resource_referenced_twice_in_one_release_is_a_manifest_error() -> None:
    with pytest.raises(InvalidManifestError, match="referenced twice"):
        _resolve(_req(logical_id="one"), _req(logical_id="two"))


# ---------------------------------------------------------------------------
# upgrade intent and release
# ---------------------------------------------------------------------------


def test_upgrade_intent_moves_to_the_new_pin_when_others_allow() -> None:
    installed = _installed("1.0.0", _consumer(A), _consumer(B))
    row = _only(_resolve(_req("^1.0.0", "1.2.0"), installed=installed, intent=Intent.UPGRADE))
    assert (row.action, row.to_version) == (Action.UPGRADE, "1.2.0")


def test_upgrade_intent_is_held_back_but_not_blocked_by_a_narrower_consumer() -> None:
    installed = _installed("1.0.0", _consumer(A, "~1.0.0", "1.0.0"), _consumer(B))
    row = _only(_resolve(_req("^1.0.0", "1.2.0"), installed=installed, intent=Intent.UPGRADE))
    assert (row.action, row.to_version, row.held_back_by) == (Action.ADOPT, "1.0.0", (A,))


def test_install_intent_never_churns_even_when_a_newer_pin_exists() -> None:
    installed = _installed("1.0.0", _consumer(A))
    assert _only(_resolve(_req("^1.0.0", "1.2.0"), installed=installed)).action is Action.ADOPT


def test_upgrade_excludes_our_own_old_range_from_the_constraint() -> None:
    # B used to accept only ~1.0.0; its new release wants ^1.2.0. Its OWN old row must not
    # block it.
    installed = _installed("1.0.0", _consumer(B, "~1.0.0", "1.0.0"))
    row = _only(_resolve(_req("^1.2.0", "1.2.0"), installed=installed, intent=Intent.UPGRADE))
    assert (row.action, row.to_version) == (Action.UPGRADE, "1.2.0")


def test_a_dropped_resource_is_released_and_flagged_when_it_was_the_last_consumer() -> None:
    shared = _installed("1.0.0", _consumer(A), _consumer(B))
    row = _only(_resolve(installed=shared, intent=Intent.UNINSTALL))
    assert (row.action, row.last_consumer) == (Action.RELEASE, False)
    assert [i.installation for i in row.impacts] == [A]

    solo = _installed("1.0.0", _consumer(B))
    assert _only(_resolve(installed=solo, intent=Intent.UNINSTALL)).last_consumer is True


def test_upgrade_releases_what_the_new_release_no_longer_references() -> None:
    other = InstalledResource(
        "prompt", "old", "1.0.0", consumers=(Consumer(B, "prompt.old", "^1.0.0", "1.0.0"),)
    )
    installed = {**_installed("1.0.0", _consumer(B)), other.key: other}
    res = _resolve(_req(), installed=installed, intent=Intent.UPGRADE)
    assert {(r.resource_key, r.action) for r in res.resources} == {
        (SCHEMA_KEY, Action.ADOPT),
        ("prompt:old", Action.RELEASE),
    }


def test_uninstall_takes_no_requested_resources() -> None:
    with pytest.raises(InvalidManifestError):
        _resolve(_req(), intent=Intent.UNINSTALL)


def test_api_response_is_serialisable_and_lists_blockers() -> None:
    res = _resolve(_req("^3.0.0", "3.0.0"))
    body = res.to_api_response()
    assert body["executable"] is False
    assert body["blockers"][0]["blocker"]["reason"] == "no_published_version"


# ---------------------------------------------------------------------------
# a resource its destination removed
# ---------------------------------------------------------------------------


def test_a_deleted_resource_whose_name_is_free_is_created_again() -> None:
    installed = _installed("1.0.0", _consumer(A), kind="pipeline", state=ResourceState.REMOVED)
    row = _only(_resolve(_req("^1.0.0", "1.2.0", kind="pipeline"), installed=installed))
    assert (row.action, row.from_version, row.to_version) == (Action.CREATE, None, "1.2.0")


@pytest.mark.parametrize("kind", ["prompt", "schema"])
def test_an_archived_resource_whose_name_is_still_held_blocks(kind: str) -> None:
    installed = _installed("1.0.0", _consumer(A), kind=kind, state=ResourceState.REMOVED)
    row = _only(_resolve(_req(kind=kind), installed=installed))
    assert row.blocker.reason is BlockReason.ARCHIVED_IN_DESTINATION
    assert row.revive is False


def test_an_archived_prompt_names_the_restore_it_has() -> None:
    installed = _installed("1.0.0", kind="prompt", state=ResourceState.REMOVED)
    row = _only(_resolve(_req(kind="prompt"), installed=installed))
    assert "restore it there" in row.blocker.message


def test_an_archived_schema_names_no_restore_it_does_not_have() -> None:
    """Schemas have no restore and no delete route: naming either sent people looking."""
    installed = _installed(
        "1.0.0", state=ResourceState.REMOVED, removed_reason="destination_removed"
    )
    row = _only(_resolve(_req(), installed=installed))
    assert row.blocker.reason is BlockReason.ARCHIVED_IN_DESTINATION
    assert "restore" not in row.blocker.message
    assert "delete" not in row.blocker.message


@pytest.mark.parametrize("reason", ["uninstalled", "rolled_back", "superseded"])
def test_a_schema_templates_retired_is_republished_onto_its_block(reason: str) -> None:
    installed = _installed("1.0.0", state=ResourceState.REMOVED, removed_reason=reason)
    row = _only(_resolve(_req("^1.0.0", "1.2.0"), installed=installed))
    assert (row.action, row.from_version, row.to_version) == (Action.UPGRADE, "1.0.0", "1.2.0")
    assert row.revive is True
    assert row.blocker is None
    assert row.to_api_response()["revive"] is True


def test_a_retired_schema_is_republished_even_at_its_own_version() -> None:
    """Reinstalling the same release still publishes: the retired major governs nothing."""
    installed = _installed("1.0.0", state=ResourceState.REMOVED, removed_reason="uninstalled")
    row = _only(_resolve(_req("^1.0.0", "1.0.0"), installed=installed))
    assert (row.action, row.to_version, row.revive) == (Action.UPGRADE, "1.0.0", True)


def test_a_schema_the_tenant_archived_stays_blocked() -> None:
    installed = _installed(
        "1.0.0", state=ResourceState.REMOVED, removed_reason="destination_removed"
    )
    row = _only(_resolve(_req(), installed=installed))
    assert row.action is Action.BLOCKED


@pytest.mark.parametrize("reason", ["uninstalled", "rolled_back", "superseded"])
def test_a_prompt_templates_retired_is_revived_like_a_schema(reason: str) -> None:
    """An uninstall archives a prompt; reinstalling used to block until each one was restored
    by hand. The worker now restores it and publishes the release as its next version."""
    installed = _installed(
        "1.0.0", kind="prompt", state=ResourceState.REMOVED, removed_reason=reason
    )
    row = _only(_resolve(_req("^1.0.0", "1.2.0", kind="prompt"), installed=installed))
    assert (row.action, row.from_version, row.to_version, row.revive) == (
        Action.UPGRADE,
        "1.0.0",
        "1.2.0",
        True,
    )


def test_a_prompt_the_tenant_archived_still_blocks_with_its_restore_remedy() -> None:
    installed = _installed(
        "1.0.0", kind="prompt", state=ResourceState.REMOVED, removed_reason="destination_removed"
    )
    row = _only(_resolve(_req(kind="prompt"), installed=installed))
    assert row.blocker.reason is BlockReason.ARCHIVED_IN_DESTINATION
    assert "restore it there" in row.blocker.message


def test_the_template_removal_reasons_are_the_ones_templates_writes() -> None:
    from domain.lineage import REMOVED_BY_DESTINATION, REMOVED_BY_ROLLBACK, REMOVED_BY_SUPERSEDE
    from domain.resolution import TEMPLATE_REMOVAL_REASONS
    from infra.installation_effects import REMOVED_BY_UNINSTALL

    assert {
        REMOVED_BY_UNINSTALL,
        REMOVED_BY_ROLLBACK,
        REMOVED_BY_SUPERSEDE,
    } == TEMPLATE_REMOVAL_REASONS
    assert REMOVED_BY_DESTINATION not in TEMPLATE_REMOVAL_REASONS
