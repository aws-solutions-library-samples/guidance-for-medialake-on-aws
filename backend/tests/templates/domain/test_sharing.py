"""Unit tests for domain.sharing — the per-kind sharing table and its keys."""

from __future__ import annotations

import pytest
from domain.manifests import ResourceKind
from domain.sharing import (
    SHARING_BY_KIND,
    SharingClass,
    allows_private_instance,
    installation_key,
    resource_key,
    split_installation_key,
)


def test_every_resource_kind_has_a_sharing_class() -> None:
    # A new kind must decide whether it can be private before it can be installed.
    assert set(SHARING_BY_KIND) == {k.value for k in ResourceKind}


@pytest.mark.parametrize("kind", ["schema", "entity-view", "node", "skill"])
def test_identity_bearing_kinds_are_always_shared(kind: str) -> None:
    assert SHARING_BY_KIND[kind] is SharingClass.IDENTITY
    assert not allows_private_instance(kind)
    with pytest.raises(ValueError, match="identity-bearing"):
        resource_key(kind, "x", instance="package:p")


@pytest.mark.parametrize("kind", ["pipeline", "prompt", "agent"])
def test_instance_kinds_may_be_private(kind: str) -> None:
    assert allows_private_instance(kind)
    assert resource_key(kind, "x") == f"{kind}:x"
    assert resource_key(kind, "x", instance="package:p") == f"{kind}:x#package:p"


def test_unknown_kind_is_refused_not_guessed() -> None:
    with pytest.raises(ValueError, match="no sharing class"):
        resource_key("dashboard", "x")


def test_installation_key_round_trips_and_is_plane_qualified() -> None:
    key = installation_key("package", "news-persona-package")
    assert key == "package:news-persona-package"
    assert split_installation_key(key) == ("package", "news-persona-package")
    # The same slug on two planes is two installations.
    assert installation_key("resource", "news-persona-package") != key


@pytest.mark.parametrize("bad", ["", "package", "package:", ":id"])
def test_split_rejects_malformed_keys(bad: str) -> None:
    with pytest.raises(ValueError):
        split_installation_key(bad)
