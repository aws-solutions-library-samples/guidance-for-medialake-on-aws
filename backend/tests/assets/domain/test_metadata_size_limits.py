"""Metadata writes are refused before anything is stored when they cannot fit.

DynamoDB caps an item at 400 KB. A namespace value is stored in its own version
row and again in the META#CORE mirror, so an oversized write used to append its
version and move its alias, then fail on the mirror; every retry added another
orphan version.
"""

import pytest
from domain.metadata_enforcement import (
    MAX_CORE_ITEM_BYTES,
    MAX_NAMESPACE_VALUE_BYTES,
    MetadataTooLarge,
    assert_metadata_fits,
    serialized_size,
)
from domain.metadata_service import (
    apply_metadata_patch,
    record_migration_namespace_write,
    record_system_namespace_write,
)
from domain.models import ComplianceStatus


class _Repo:
    def __init__(self, core):
        self.core = core
        self.versions: dict = {}
        self.aliases: dict = {}
        self.core_updates = 0

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self.core

    def update_meta_core(self, tenant_id, asset_id, updates, **_):  # noqa: ARG002
        self.core_updates += 1
        self.core = {**self.core, **updates}
        return self.core

    def get_meta_alias(self, tenant_id, asset_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def put_meta_version(self, tenant_id, asset_id, namespace, version, **_):  # noqa: ARG002
        self.versions.setdefault(namespace, {})[int(version["version"])] = dict(version)

    def update_meta_alias(self, tenant_id, asset_id, namespace, updates):  # noqa: ARG002
        self.aliases[namespace] = {**self.aliases.get(namespace, {}), **updates}
        return self.aliases[namespace]


class _Validator:
    def validate(self, applied_schemas, patch):  # noqa: ARG002
        return ComplianceStatus.UNVALIDATED, []


class _Direct:
    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct"}


def _blob(n_bytes: int) -> dict:
    """A namespace value whose JSON form is close to ``n_bytes``."""
    return {"text": "x" * n_bytes}


def _assert_nothing_written(repo: _Repo) -> None:
    assert repo.versions == {}
    assert repo.aliases == {}
    assert repo.core_updates == 0


# -- the size check itself ----------------------------------------------------


def test_serialized_size_counts_utf8_bytes():
    assert serialized_size({"a": "é"}) == len('{"a":"é"}'.encode())


def test_a_value_at_the_limit_fits_and_one_byte_more_does_not():
    overhead = serialized_size({"text": ""})
    at_limit = {"text": "x" * (MAX_NAMESPACE_VALUE_BYTES - overhead)}
    assert serialized_size(at_limit) == MAX_NAMESPACE_VALUE_BYTES
    assert_metadata_fits({"metadata": {}}, {"ns": at_limit})

    over = {"text": "x" * (MAX_NAMESPACE_VALUE_BYTES - overhead + 1)}
    with pytest.raises(MetadataTooLarge) as exc:
        assert_metadata_fits({"metadata": {}}, {"ns": over})
    assert exc.value.namespace == "ns"


def test_values_that_fit_alone_can_still_overflow_the_core_item():
    """Two namespaces under the per-value limit, together over the item budget."""
    each = _blob(MAX_CORE_ITEM_BYTES // 2 + 1024)
    assert serialized_size(each) <= MAX_NAMESPACE_VALUE_BYTES
    with pytest.raises(MetadataTooLarge) as exc:
        assert_metadata_fits({"metadata": {"a": each}}, {"b": each})
    assert exc.value.namespace is None


def test_replacing_a_namespace_counts_the_new_value_not_both():
    big = _blob(MAX_CORE_ITEM_BYTES // 2 + 1024)
    # The existing value of "a" is replaced, not added to.
    assert_metadata_fits({"metadata": {"a": big}}, {"a": big})


# -- every write path refuses before writing ----------------------------------


def test_user_patch_too_large_writes_nothing():
    repo = _Repo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(MetadataTooLarge):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": _blob(MAX_NAMESPACE_VALUE_BYTES)},
            user_id="u1",
            validator=_Validator(),
            write_mode_resolver=_Direct(),
        )
    _assert_nothing_written(repo)


def test_user_patch_counts_the_merged_value():
    """A small patch onto a large stored value is measured after the merge."""
    stored = {"text": "x" * (MAX_NAMESPACE_VALUE_BYTES - 100)}
    repo = _Repo({"asset_id": "a1", "schemas": [], "metadata": {"dc": stored}})
    with pytest.raises(MetadataTooLarge):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": {"more": "y" * 200}},
            user_id="u1",
            validator=_Validator(),
            write_mode_resolver=_Direct(),
        )
    _assert_nothing_written(repo)


def test_system_write_too_large_writes_nothing():
    repo = _Repo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(MetadataTooLarge):
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="technical",
            value=_blob(MAX_NAMESPACE_VALUE_BYTES),
            principal="system",
            write_mode_resolver=_Direct(),
        )
    _assert_nothing_written(repo)


def test_migration_write_too_large_writes_nothing():
    repo = _Repo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(MetadataTooLarge):
        record_migration_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="dc",
            value=_blob(MAX_NAMESPACE_VALUE_BYTES),
            principal="u1",
            migration_id="m1",
        )
    _assert_nothing_written(repo)


def test_a_normal_write_is_unaffected():
    repo = _Repo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"general": {"format": "MPEG-4"}},
        principal="system",
        write_mode_resolver=_Direct(),
    )
    assert result["state"] == "production"
    assert repo.versions["technical"][1]["value"] == {"general": {"format": "MPEG-4"}}


def test_too_large_is_not_a_value_error():
    """Routes map ValueError to 404; an oversized write is not a missing asset."""
    assert not issubclass(MetadataTooLarge, ValueError)
