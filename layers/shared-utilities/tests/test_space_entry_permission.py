"""The entry permission of a Space: ``spaces.<id>:open``.

Named matcher cases the Spaces design relies on: one Space's entry permission never
opens another Space, the tenant wildcard opens every Space, and the platform wildcard
opens none. Nothing here assumes the matcher already answers so; each case is asserted.
"""

from __future__ import annotations

import pytest
from shared_utilities.permissions import (
    ACTIONS,
    RESOURCES,
    SPACE_ACTIONS,
    permission_granted,
)

AGENTS = "spaces.agents:open"


def test_spaces_and_open_are_catalogued() -> None:
    assert "spaces" in RESOURCES
    assert "open" in ACTIONS
    assert {"open"} == SPACE_ACTIONS


@pytest.mark.parametrize(
    ("granted", "expected"),
    [
        (["spaces.agents:open"], True),
        # One Space's entry permission never opens another Space.
        (["spaces.library:open"], False),
        (["spaces.agent:open"], False),
        (["spaces.agents-two:open"], False),
        # The tenant wildcard matches every Space.
        (["*:*"], True),
        (["*:open"], True),
        # The hierarchy wildcard over spaces matches every Space.
        (["spaces.*:open"], True),
        (["spaces:open"], False),
        # The platform wildcard matches none.
        (["platform.*:*"], False),
        (["platform.*:open"], False),
        # Another action on the same Space is not the entry permission.
        (["spaces.agents:read"], False),
        (["spaces.agents:*"], True),
        ([], False),
    ],
)
def test_entry_permission_matching(granted: list[str], expected: bool) -> None:
    assert permission_granted(granted, AGENTS) is expected


@pytest.mark.parametrize("space_id", ["Agents", "AGENTS", "agents.x", "agents/x", "a b", ""])
def test_case_and_shape_differences_do_not_match(space_id: str) -> None:
    # The matcher is exact and case sensitive: a grant for `agents` is not a grant
    # for another spelling of it.
    assert permission_granted(["spaces.agents:open"], f"spaces.{space_id}:open") is False


def test_manifest_id_bounds_are_two_and_32() -> None:
    from pydantic import ValidationError
    from shared_utilities.space_manifest import SpaceManifest

    base = {
        "name": "D",
        "icon": "I",
        "description": "d",
        "version": "1.0.0",
        "entry": "src/index.tsx",
        "accent": "teal",
        "tagline": "t",
    }
    SpaceManifest.model_validate({**base, "id": "ab"})
    SpaceManifest.model_validate({**base, "id": "a" * 32})
    for bad in ("a", "a" * 33):
        with pytest.raises(ValidationError):
            SpaceManifest.model_validate({**base, "id": bad})


def test_the_shell_id_is_reserved_in_the_model_and_the_entry_pattern() -> None:
    import pytest
    from pydantic import ValidationError
    from shared_utilities.space_manifest import (
        RESERVED_SPACE_IDS,
        SPACE_ID_RE,
        SPACE_ID_SHAPE_RE,
        SpaceManifest,
    )

    assert RESERVED_SPACE_IDS == ("shell",)
    assert SPACE_ID_RE.fullmatch("shell") is None
    assert SPACE_ID_SHAPE_RE.fullmatch("shell") is not None  # the preference store may use it
    assert SPACE_ID_RE.fullmatch("shell-two") and SPACE_ID_RE.fullmatch("my-shell")

    base = {
        "id": "demo", "name": "Demo", "icon": "Sparkles", "description": "x",
        "version": "1.0.0", "entry": "src/index.tsx", "accent": "teal", "tagline": "x",
    }  # fmt: skip
    SpaceManifest.model_validate(base)
    with pytest.raises(ValidationError):
        SpaceManifest.model_validate({**base, "id": "shell"})


@pytest.mark.parametrize("bad", ["demo\n", "shell\n", "\ndemo", "shell", "demo ", " demo"])
def test_the_model_refuses_an_id_the_other_four_places_refuse(bad: str) -> None:
    from pydantic import ValidationError
    from shared_utilities.space_manifest import SpaceManifest

    base = {
        "id": "demo", "name": "Demo", "icon": "Sparkles", "description": "x",
        "version": "1.0.0", "entry": "src/index.tsx", "accent": "teal", "tagline": "x",
    }  # fmt: skip
    with pytest.raises(ValidationError):
        SpaceManifest.model_validate({**base, "id": bad})
