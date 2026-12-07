"""Unit tests for the uploads domain's seed_managed_intake custom resource handler.

It seeds the protected intake alias on the managed connector, which the connectors
domain seeds. It must never touch the connectors table or invoke connector code, and
the connector id it names must be the one the connectors domain derives.

"""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

# Loaded under a unique module name: the other custom-resource tests sys.path-import
# their own ``handler``, and sharing the name lets whichever imports first shadow it.
_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "seed_managed_intake"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("seed_managed_intake_handler", _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

CONNECTORS_TABLE = "ml-dev-connectors"
ALIASES_TABLE = "ml-dev-upload-aliases"
BUCKET = "ml-dev-uploads-123456789012-us-east-1"
TENANT = "default"


def _event(request_type="Create", **overrides):
    props = {
        "UploadAliasesTableName": ALIASES_TABLE,
        "UploadsBucketName": BUCKET,
        "DefaultTenantId": TENANT,
        "SeedRevision": "1",
    }
    props.update(overrides)
    return {"RequestType": request_type, "ResourceProperties": props}


@pytest.fixture
def tables():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        for name in (CONNECTORS_TABLE, ALIASES_TABLE):
            ddb.create_table(
                TableName=name,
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
        _mod.dynamodb = ddb
        yield ddb


def _aliases(ddb):
    # Grant and ALLOWLIST rows share the table; count alias records only.
    return [
        i for i in ddb.Table(ALIASES_TABLE).scan()["Items"] if i["SK"].startswith("UPLOAD_ALIAS#")
    ]


class TestTheAlias:
    def test_it_seeds_one_protected_alias_and_no_connector(self, tables):
        _mod.handler(_event(), MagicMock())
        (alias,) = _aliases(tables)
        assert alias["system"] is True
        assert tables.Table(CONNECTORS_TABLE).scan()["Items"] == []

    def test_the_alias_names_the_connector_the_connectors_domain_seeds(self, tables):
        import sys

        backend_api = Path(__file__).resolve().parents[4] / "backend" / "src" / "connectors"
        sys.path.insert(0, str(backend_api))
        try:
            spec = importlib.util.spec_from_file_location(
                "seed_managed_connector_handler",
                Path(__file__).parents[3]
                / "custom_resources"
                / "seed_managed_connector"
                / "handler.py",
            )
            assert spec is not None
        finally:
            sys.path.remove(str(backend_api))
        expected = str(
            __import__("uuid").uuid5(
                __import__("uuid").UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8"),
                f"medialake:connector:{TENANT}:{BUCKET}",
            )
        )
        managed = (backend_api / "api" / "managed_intake.py").read_text()
        assert '_ID_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")' in managed
        assert 'f"medialake:connector:{tenant_id}:{bucket_name}"' in managed
        _mod.handler(_event(), MagicMock())
        assert _aliases(tables)[0]["connectorId"] == expected

    def test_uploads_are_keyed_apart_from_saves(self, tables):
        _mod.handler(_event(), MagicMock())
        assert _aliases(tables)[0]["destinationPrefix"] == f"shared/{TENANT}/uploads/"

    def test_a_second_deploy_seeds_no_second_alias(self, tables):
        _mod.handler(_event(), MagicMock())
        _mod.handler(_event("Update", SeedRevision="2"), MagicMock())
        assert len(_aliases(tables)) == 1

    def test_an_operator_owned_alias_is_left_alone(self, tables):
        _mod.handler(_event(), MagicMock())
        alias = _aliases(tables)[0]
        tables.Table(ALIASES_TABLE).update_item(
            Key={"PK": alias["PK"], "SK": alias["SK"]},
            UpdateExpression="SET seededBy = :o, displayName = :n",
            ExpressionAttributeValues={":o": "operator", ":n": "Ours"},
        )
        _mod.handler(_event("Update", SeedRevision="2"), MagicMock())
        assert _aliases(tables)[0]["displayName"] == "Ours"

    def test_the_alias_survives_a_stack_delete(self, tables):
        _mod.handler(_event(), MagicMock())
        out = _mod.handler(_event("Delete"), MagicMock())
        assert out["PhysicalResourceId"] == f"seed-managed-intake-{TENANT}"
        assert len(_aliases(tables)) == 1


def _alias_id(ddb):
    return _aliases(ddb)[0]["aliasId"]


def _allowlist(ddb):
    item = (
        ddb.Table(ALIASES_TABLE)
        .get_item(
            Key={"PK": f"TENANT#{TENANT}#UPLOAD_TARGET#ALIAS#{_alias_id(ddb)}", "SK": "ALLOWLIST"}
        )
        .get("Item")
    )
    return item


class TestTheIntakeAliasIsUploadable:
    """The intake alias is the only upload target the uploader offers. It is open
    by default (no access row), so anyone holding uploads:create may use it, and
    an operator's restriction or closure is never undone by a redeploy."""

    def test_a_fresh_install_writes_no_access_row_or_grants(self, tables):
        _mod.handler(_event(), MagicMock())
        assert _allowlist(tables) is None
        assert not [
            i
            for i in tables.Table(ALIASES_TABLE).scan()["Items"]
            if i["SK"].startswith("UPLOAD_GRANT#")
        ]

    def test_an_operator_closure_survives_a_redeploy(self, tables):
        _mod.handler(_event(), MagicMock())
        alias_id = _alias_id(tables)
        key = {"PK": f"TENANT#{TENANT}#UPLOAD_TARGET#ALIAS#{alias_id}", "SK": "ALLOWLIST"}
        tables.Table(ALIASES_TABLE).put_item(
            Item={**key, "uploadAccess": "closed", "tenantId": TENANT}
        )
        _mod.handler(_event("Update"), MagicMock())
        assert _allowlist(tables)["uploadAccess"] == "closed"


class TestRefusals:
    def test_no_bucket_is_a_hard_failure(self, tables):
        # Without the bucket the connector id cannot be derived.
        with pytest.raises(ValueError, match="UploadsBucketName"):
            _mod.handler(_event(UploadsBucketName=""), MagicMock())
