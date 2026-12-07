"""Concurrent metadata writes no longer revert each other (moto, real repository).

Each test reproduces an interleaving that used to lose data:

* two writers on different namespaces: each rewrote META#CORE's whole
  ``metadata`` map from the copy it read, so the second reverted the first in
  GET and search;
* two writers on one namespace: the older one's alias move landed last and
  moved ``production`` and the mirror backwards;
* promote racing a new candidate: promote cleared a candidate it had never read.
"""

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"
T, A = "t1", "a1"
PK = f"TENANT#{T}#ASSET#{A}"


class _Direct:
    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct", "versioning_enabled": True}


class _NonVersioned:
    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct", "versioning_enabled": False}


class _Unvalidated:
    def validate(self, applied_schemas, patch):  # noqa: ARG002
        from domain.models import ComplianceStatus

        return ComplianceStatus.UNVALIDATED, []


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        r = AssetRepository(TABLE)
        r._table.put_item(
            Item={"PK": PK, "SK": "META#CORE", "asset_id": A, "schemas": [], "metadata": {}}
        )
        yield r


class _StaleCore:
    """Delegates to the real repository but hands out an old META#CORE read."""

    def __init__(self, inner, snapshot):
        self._inner = inner
        self._snapshot = snapshot

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self._snapshot

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _system_write(repo, namespace, value, resolver=None):
    from domain.metadata_service import record_system_namespace_write

    return record_system_namespace_write(
        repo,
        tenant_id=T,
        asset_id=A,
        namespace=namespace,
        value=value,
        principal="system",
        write_mode_resolver=resolver or _Direct(),
    )


def _user_patch(repo, patch, resolver=None):
    from domain.metadata_service import apply_metadata_patch

    return apply_metadata_patch(
        repo,
        tenant_id=T,
        asset_id=A,
        patch=patch,
        user_id="u1",
        validator=_Unvalidated(),
        write_mode_resolver=resolver or _Direct(),
    )


def _mirror(repo):
    return repo.find_meta_core(T, A)["metadata"]


# -- different namespaces -----------------------------------------------------


@pytest.mark.parametrize("resolver", [_Direct(), _NonVersioned()], ids=["versioned", "simple"])
def test_a_user_patch_does_not_revert_a_concurrent_pipeline_write(repo, resolver):
    stale = repo.find_meta_core(T, A)  # the user's request reads the core first
    _system_write(repo, "technical", {"format": "MPEG-4"}, resolver)  # then the worker lands

    result = _user_patch(_StaleCore(repo, stale), {"dc": {"title": "News"}}, resolver)

    assert result.ok
    assert _mirror(repo) == {"technical": {"format": "MPEG-4"}, "dc": {"title": "News"}}
    # The core the route returns is the current one, not the stale copy.
    assert result.updated_core["metadata"]["technical"] == {"format": "MPEG-4"}


def test_a_pipeline_write_does_not_revert_a_concurrent_user_patch(repo):
    stale = repo.find_meta_core(T, A)
    _user_patch(repo, {"dc": {"title": "News"}})

    _system_write(_StaleCore(repo, stale), "technical", {"format": "MPEG-4"})

    assert _mirror(repo) == {"technical": {"format": "MPEG-4"}, "dc": {"title": "News"}}


def test_a_promote_does_not_revert_another_namespace(repo):
    from domain.metadata_service import repoint_production

    class _Review:
        def resolve(self, applied_schemas, namespace):  # noqa: ARG002
            return {"write_mode": "review", "versioning_enabled": True}

    _system_write(repo, "dc", {"title": "draft"}, _Review())  # v1 held as candidate
    stale = repo.find_meta_core(T, A)
    _system_write(repo, "technical", {"format": "MPEG-4"})

    repoint_production(
        _StaleCore(repo, stale),
        tenant_id=T,
        asset_id=A,
        namespace="dc",
        n=1,
        user_id="u2",
        action="promote",
    )

    assert _mirror(repo) == {"technical": {"format": "MPEG-4"}, "dc": {"title": "draft"}}


# -- one namespace ------------------------------------------------------------


def test_an_older_write_landing_last_does_not_move_production_backwards(repo):
    """Writer A appends v1; writer B appends v2 and moves its alias; then A's
    alias move arrives. Production, latest and the mirror stay on v2."""

    class _InterleaveAfterAppend:
        def __init__(self, inner):
            self._inner = inner
            self._fired = False

        def put_meta_version(self, *args, **kwargs):
            self._inner.put_meta_version(*args, **kwargs)
            if not self._fired:
                self._fired = True
                _system_write(repo, "technical", {"probe": "B"})

        def __getattr__(self, name):
            return getattr(self._inner, name)

    result_a = _system_write(_InterleaveAfterAppend(repo), "technical", {"probe": "A"})

    alias = repo.get_meta_alias(T, A, "technical")
    assert (alias["production"], alias["latest"]) == (2, 2)
    assert _mirror(repo)["technical"] == {"probe": "B"}
    assert result_a["version"] == 1
    assert result_a["superseded"] is True
    assert result_a["gate_reason"] == "superseded_by_newer_version"
    # A's value is kept as history.
    assert repo.get_meta_version(T, A, "technical", 1)["value"] == {"probe": "A"}


def test_a_promote_does_not_clear_a_candidate_it_never_read(repo):
    from domain.metadata_service import repoint_production
    from infra.repositories import WriteConflict

    class _Review:
        def resolve(self, applied_schemas, namespace):  # noqa: ARG002
            return {"write_mode": "review", "versioning_enabled": True}

    _system_write(repo, "dc", {"title": "v1"})  # production v1
    _system_write(repo, "dc", {"title": "v2"}, _Review())  # candidate v2
    stale_alias = repo.get_meta_alias(T, A, "dc")
    _system_write(repo, "dc", {"title": "v3"}, _Review())  # candidate v3 lands

    class _StaleAlias:
        def get_meta_alias(self, *args):  # noqa: ARG002
            return stale_alias

        def __getattr__(self, name):
            return getattr(repo, name)

    with pytest.raises(WriteConflict):
        repoint_production(
            _StaleAlias(),
            tenant_id=T,
            asset_id=A,
            namespace="dc",
            n=2,
            user_id="u2",
            action="promote",
        )

    alias = repo.get_meta_alias(T, A, "dc")
    assert (alias["production"], alias["candidate"]) == (1, 3)
    assert _mirror(repo)["dc"] == {"title": "v1"}


def test_a_migration_does_not_revert_another_namespace(repo):
    from domain.metadata_service import record_migration_namespace_write

    stale = repo.find_meta_core(T, A)
    _system_write(repo, "technical", {"format": "MPEG-4"})

    record_migration_namespace_write(
        _StaleCore(repo, stale),
        tenant_id=T,
        asset_id=A,
        namespace="dc",
        value={"title": "migrated"},
        principal="u1",
        migration_id="m1",
    )

    assert _mirror(repo) == {"technical": {"format": "MPEG-4"}, "dc": {"title": "migrated"}}
