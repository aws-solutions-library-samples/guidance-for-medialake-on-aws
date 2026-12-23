"""``infra.people_directory``: the names of the people who made links, read on the
entity service's own identity so every reader of an entity page sees them."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from infra import people_directory


@pytest.fixture(autouse=True)
def _clear_cache():
    people_directory._cache.clear()
    yield
    people_directory._cache.clear()


def _users(*rows: dict) -> list[dict]:
    return list(rows)


ADA = {"userId": "u-1", "givenName": "Ada", "familyName": "Example", "email": "ada@example.com"}
NO_NAME = {"userId": "u-2", "email": "second@example.com"}
NOTHING = {"userId": "u-3"}


def test_it_names_only_the_people_asked_for():
    with patch.object(people_directory, "list_tenant_users", return_value=_users(ADA, NO_NAME)):
        assert people_directory.names_of("t-1", ["u-1"]) == {"u-1": "Ada Example"}


def test_a_person_with_no_name_is_shown_by_email_and_never_by_id():
    with patch.object(people_directory, "list_tenant_users", return_value=_users(NO_NAME, NOTHING)):
        assert people_directory.names_of("t-1", ["u-2", "u-3", "u-9"]) == {
            "u-2": "second@example.com"
        }


def test_it_signs_as_the_entity_service_for_the_callers_tenant():
    with patch.object(people_directory, "list_tenant_users", return_value=_users(ADA)) as read:
        people_directory.names_of("t-1", ["u-1"])
    read.assert_called_once_with("t-1", source_service="entity-service")


def test_one_read_serves_a_page_that_opens_several_sections():
    with patch.object(people_directory, "list_tenant_users", return_value=_users(ADA)) as read:
        for _ in range(4):
            people_directory.names_of("t-1", ["u-1"])
    assert read.call_count == 1


def test_tenants_do_not_share_names():
    answers = {"t-1": _users(ADA), "t-2": _users({"userId": "u-1", "givenName": "Other"})}
    with patch.object(people_directory, "list_tenant_users", side_effect=lambda t, **_: answers[t]):
        assert people_directory.names_of("t-1", ["u-1"]) == {"u-1": "Ada Example"}
        assert people_directory.names_of("t-2", ["u-1"]) == {"u-1": "Other"}


def test_names_are_read_again_after_the_cache_expires():
    with (
        patch.object(people_directory, "list_tenant_users", return_value=_users(ADA)) as read,
        patch.object(people_directory.time, "monotonic", side_effect=[0.0, 30.0, 61.0]),
    ):
        for _ in range(3):
            people_directory.names_of("t-1", ["u-1"])
    assert read.call_count == 2


def test_an_unreachable_directory_is_not_cached_and_fails_no_read():
    with patch.object(people_directory, "list_tenant_users", return_value=[]) as read:
        assert people_directory.names_of("t-1", ["u-1"]) == {}
        assert people_directory.names_of("t-1", ["u-1"]) == {}
    assert read.call_count == 2
    with patch.object(people_directory, "list_tenant_users", side_effect=RuntimeError("down")):
        assert people_directory.names_of("t-1", ["u-1"]) == {}


@pytest.mark.parametrize(("tenant", "ids"), [("", ["u-1"]), ("t-1", []), ("t-1", ["", None])])
def test_nothing_to_ask_means_no_read(tenant, ids):
    with patch.object(people_directory, "list_tenant_users") as read:
        assert people_directory.names_of(tenant, ids) == {}
    read.assert_not_called()
