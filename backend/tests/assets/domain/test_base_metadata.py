"""descriptive.base: the fixed model and the expected-version write (Unit E)."""

from __future__ import annotations

import boto3
import pytest
from domain.base_metadata import (
    BASE_NAMESPACE,
    BaseMetadataInvalid,
    base_version,
    base_view,
    normalize_base_fields,
)
from domain.metadata_service import (
    MetadataVersionConflict,
    apply_metadata_patch,
    record_system_namespace_write,
)
from moto import mock_aws

from tests.assets.domain.metadata_fakes import (
    AcceptingValidator,
    BindingResolver,
    ClosedBlockValidator,
)

T, A, TABLE = "t1", "a1", "assets-base-test"
PK = f"TENANT#{T}#ASSET#{A}"


class _Direct:
    def resolve(self, _schemas, _namespace):
        return {"write_mode": "direct", "require_compliant": False}


class _Unpinned:
    def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
        from domain.models import ComplianceStatus

        return ComplianceStatus.UNVALIDATED, [], {}


def test_a_key_the_block_does_not_name_passes_through_for_the_block_to_refuse():
    assert normalize_base_fields({"title": "x", "tags": ["B"]}) == {"title": "x", "tags": ["b"]}


# -- the fixed model -------------------------------------------------------------


def test_tags_are_normalized_and_description_kept():
    assert normalize_base_fields({"tags": [" Beta", "alpha", "beta"], "description": "d"}) == {
        "tags": ["alpha", "beta"],
        "description": "d",
    }


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        ({"description": 3}, "type"),
        ({"description": "x" * 4097}, "max_length"),
        ({"tags": "a"}, "type"),
        ({"tags": [f"t{i}" for i in range(101)]}, "max_items"),
        ({"tags": ["x" * 129]}, "max_length"),
    ],
)
def test_values_outside_the_model_are_refused(value, rule):
    with pytest.raises(BaseMetadataInvalid) as exc:
        normalize_base_fields(value)
    assert exc.value.errors[0]["rule"] == rule
    assert exc.value.errors[0]["field"].startswith(f"{BASE_NAMESPACE}.")


def test_a_minted_flat_value_reads_as_version_one():
    core = {"metadata": {BASE_NAMESPACE: {"tags": ["a"]}}}
    assert base_version(core, None) == 1
    assert base_version({}, None) == 0
    assert base_version(core, {"production": 4}) == 4
    assert base_view(core, None) == {"description": "", "tags": ["a"], "version": 1}


# -- writes against a real (moto) repository -------------------------------------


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
            Item={
                "PK": PK,
                "SK": "META#CORE",
                "asset_id": A,
                "tenant_id": T,
                "title": "Clip",
                "status": "active",
                # As registration mints it: a flat value with no version row.
                "metadata": {BASE_NAMESPACE: {"tags": ["alpha"]}},
            }
        )
        yield r


def _write(repo, fields, expected):
    return apply_metadata_patch(
        repo,
        tenant_id=T,
        asset_id=A,
        patch={BASE_NAMESPACE: fields},
        user_id="u1",
        validator=_Unpinned(),
        write_mode_resolver=_Direct(),
        expected_versions={BASE_NAMESPACE: expected},
    )


def test_the_first_edit_of_a_minted_value_starts_from_version_one(repo):
    result = _write(repo, {"description": "Sunset"}, expected=1)
    assert result.ok
    entry = result.results[0]
    assert (entry["from_version"], entry["version"], entry["state"]) == (1, 2, "production")
    core = repo.find_meta_core(T, A)
    assert core["metadata"][BASE_NAMESPACE] == {"tags": ["alpha"], "description": "Sunset"}


def test_an_edit_based_on_an_old_version_is_refused_and_keeps_the_newer_value(repo):
    _write(repo, {"tags": ["alpha", "beta"]}, expected=1)
    with pytest.raises(MetadataVersionConflict) as exc:
        _write(repo, {"tags": ["alpha", "gamma"]}, expected=1)
    assert (exc.value.expected, exc.value.current) == (1, 2)
    core = repo.find_meta_core(T, A)
    assert core["metadata"][BASE_NAMESPACE]["tags"] == ["alpha", "beta"]


def test_a_pipeline_replace_must_fit_the_block(repo):
    from domain.metadata_service import MetadataValidationFailed

    with pytest.raises(MetadataValidationFailed) as refused:
        record_system_namespace_write(
            repo,
            tenant_id=T,
            asset_id=A,
            namespace=BASE_NAMESPACE,
            value={"title": "two titles"},
            principal="svc",
            write_mode_resolver=BindingResolver([{"schema_id": BASE_NAMESPACE}]),
            validator=ClosedBlockValidator({"description": {"type": "string"}, "tags": {}}),
        )
    assert [(e["field"], e["rule"]) for e in refused.value.errors] == [
        ("title", "unevaluatedProperties")
    ]


def test_a_pipeline_description_keeps_the_tags(repo):
    """A pipeline writing only a description must not erase the asset's tags."""
    record_system_namespace_write(
        repo,
        tenant_id=T,
        asset_id=A,
        namespace=BASE_NAMESPACE,
        value={"description": "A red bicycle against a brick wall."},
        principal="svc",
        write_mode_resolver=_Direct(),
        validator=AcceptingValidator(),
    )
    core = repo.find_meta_core(T, A)
    assert core["metadata"][BASE_NAMESPACE] == {
        "tags": ["alpha"],
        "description": "A red bicycle against a brick wall.",
    }


def test_a_pipeline_can_still_clear_the_tags(repo):
    record_system_namespace_write(
        repo,
        tenant_id=T,
        asset_id=A,
        namespace=BASE_NAMESPACE,
        value={"tags": []},
        principal="svc",
        write_mode_resolver=_Direct(),
        validator=AcceptingValidator(),
    )
    assert repo.find_meta_core(T, A)["metadata"][BASE_NAMESPACE]["tags"] == []
