"""Default entry grants of the system permission sets (``spaces.<id>:open``).

Viewer opens Library only. Editor opens Library, Agents and Console. Admin's tenant wildcard
opens every Space. The Platform operator set opens Console by name, because its wildcard
``platform.*:*`` matches no entry permission. One Space's grant never opens another.
"""

from __future__ import annotations

import pytest
from shared_utilities.permissions import permission_granted
from shared_utilities.system_permission_sets import (
    PLATFORM_OPERATORS_ID,
    SYSTEM_EDITOR_ID,
    SYSTEM_PERMISSION_SETS,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
    build_system_permission_sets,
    definitions_hash,
)

FIRST_PARTY = ["console", "library", "agents"]

# The hash before the default grants were added (the previous system set definitions).
HASH_BEFORE_ENTRY_GRANTS = "42fece3567a817d1a5f7f4b61d8be4fe9c20f299b609fad679a2ed1a54a1941e"

# Permissions travel in one token claim capped at 2,048 bytes (pre_token_gen).
TOKEN_CLAIM_CAP = 2048


def _granted(set_id: str) -> list[str]:
    return [k for k, v in SYSTEM_PERMISSION_SETS[set_id]["permissions"].items() if v]


def _entry_grants(set_id: str) -> set[str]:
    return {k for k in _granted(set_id) if k.startswith("spaces.")}


def _opens(set_id: str, space: str) -> bool:
    return permission_granted(_granted(set_id), f"spaces.{space}:open")


@pytest.mark.parametrize(
    ("set_id", "opens"),
    [
        (SYSTEM_VIEWER_ID, {"library"}),
        (SYSTEM_EDITOR_ID, {"library", "agents", "console"}),
        (TENANT_ADMINISTRATORS_ID, {"library", "agents", "console", "any-customer-space"}),
        (PLATFORM_OPERATORS_ID, {"console"}),
    ],
)
def test_each_system_set_opens_exactly_its_default_spaces(set_id: str, opens: set[str]) -> None:
    for space in [*FIRST_PARTY, "any-customer-space"]:
        assert _opens(set_id, space) is (space in opens), (set_id, space)


def test_viewer_holds_the_library_entry_grant_and_no_other() -> None:
    assert _entry_grants(SYSTEM_VIEWER_ID) == {"spaces.library:open"}


def test_editor_holds_three_named_grants_and_no_space_wildcard() -> None:
    assert _entry_grants(SYSTEM_EDITOR_ID) == {
        "spaces.library:open",
        "spaces.agents:open",
        "spaces.console:open",
    }


def test_platform_operator_gains_console_by_name_and_keeps_the_platform_plane() -> None:
    perms = SYSTEM_PERMISSION_SETS[PLATFORM_OPERATORS_ID]["permissions"]
    assert perms == {"platform.*:*": True, "spaces.console:open": True}
    # The wildcard alone opens nothing; the named grant is what opens Console.
    assert permission_granted(["platform.*:*"], "spaces.console:open") is False


def test_admin_set_is_still_only_the_tenant_wildcard() -> None:
    assert SYSTEM_PERMISSION_SETS[TENANT_ADMINISTRATORS_ID]["permissions"] == {"*:*": True}


def test_non_default_tenant_has_the_same_grants_and_no_platform_set() -> None:
    sets = build_system_permission_sets(is_default=False)
    assert PLATFORM_OPERATORS_ID not in sets
    assert (
        sets[SYSTEM_VIEWER_ID]["permissions"]
        == SYSTEM_PERMISSION_SETS[SYSTEM_VIEWER_ID]["permissions"]
    )
    assert (
        sets[SYSTEM_EDITOR_ID]["permissions"]
        == SYSTEM_PERMISSION_SETS[SYSTEM_EDITOR_ID]["permissions"]
    )


def test_definitions_hash_changed_with_the_grants() -> None:
    assert definitions_hash() != HASH_BEFORE_ENTRY_GRANTS


def test_definitions_hash_follows_the_entry_grants(monkeypatch: pytest.MonkeyPatch) -> None:
    # The hash is what makes a redeploy re-seed the sets: dropping or adding one entry grant
    # must change it.
    before = definitions_hash()
    viewer = SYSTEM_PERMISSION_SETS[SYSTEM_VIEWER_ID]["permissions"]
    monkeypatch.delitem(viewer, "spaces.library:open")
    assert definitions_hash() != before
    monkeypatch.setitem(viewer, "spaces.library:open", True)
    assert definitions_hash() == before
    monkeypatch.setitem(viewer, "spaces.console:open", True)
    assert definitions_hash() != before


@pytest.mark.parametrize(("set_id", "size"), [(SYSTEM_VIEWER_ID, 563), (SYSTEM_EDITOR_ID, 1957)])
def test_token_claim_size_with_the_grants(set_id: str, size: int) -> None:
    claim = ",".join(sorted(_granted(set_id)))
    assert len(claim) == size
    assert len(claim) <= TOKEN_CLAIM_CAP
