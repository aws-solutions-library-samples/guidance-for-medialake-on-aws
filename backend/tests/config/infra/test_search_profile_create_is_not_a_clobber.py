"""A create must never replace an existing profile.

The concern: `create_search_profile`
takes `profileId` from the request body and calls `put_profile(profile)` without an
`expected_revision`, so a POST repeating an existing id would reset that profile to
draft/revision 1 and discard its bindings, facets, sorts and ranking rules.

The write is NOT unconditional — `expected_revision=None` selects
`ConditionExpression="attribute_not_exists(SK)"`, so DynamoDB itself rejects the
second create. This pins that, because the guard lives in a default argument two
modules away from the route and is easy to "simplify" away. It also pins the
distinction from the update path, which passes an explicit revision and must
therefore be allowed to replace.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
# Both entries: the config Lambdas import their siblings FLAT (`from infra import …`)
# because Lambda unpacks each function at /var/task with no package nesting.
for _p in (_src, _config_src):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TABLE_NAME = "test-config-table"


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        _create_table()
        from infra import search_profile_repository

        yield search_profile_repository


def _profile(status="published", revision=1):
    from domain.search_profile import ProfileStatus, SearchProfile

    return SearchProfile(
        profile_id="sp-editorial",
        tenant_id="t-1",
        name="Editorial",
        status=ProfileStatus(status),
        revision=revision,
    )


class TestCreateCannotClobber:
    def test_a_second_create_of_the_same_id_conflicts(self, repo):
        from shared_utilities.exceptions import ConflictError

        repo.put_profile(_profile())
        with pytest.raises(ConflictError):
            repo.put_profile(_profile(status="draft", revision=1))

    def test_the_stored_profile_is_untouched_by_the_refused_create(self, repo):
        """The point of the guard: a published profile must not silently become a
        draft at revision 1 with its configuration gone."""
        from shared_utilities.exceptions import ConflictError

        repo.put_profile(_profile(status="published", revision=5))
        with pytest.raises(ConflictError):
            repo.put_profile(_profile(status="draft", revision=1))

        stored = repo.get_profile("t-1", "sp-editorial")
        assert stored.status.value == "published"
        assert stored.revision == 5

    def test_an_update_with_the_expected_revision_still_replaces(self, repo):
        """The guard must not break the authoring path it is not aimed at."""
        import dataclasses

        repo.put_profile(_profile(status="published", revision=5))
        renamed = dataclasses.replace(_profile(status="published", revision=6), name="Renamed")
        repo.put_profile(renamed, expected_revision=5)
        assert repo.get_profile("t-1", "sp-editorial").name == "Renamed"
