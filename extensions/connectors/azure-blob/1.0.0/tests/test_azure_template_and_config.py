"""The shipped type definition against the platform's own reader, and the settings rules."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import config as cfg
import pytest
import yaml
from shared_utilities.copy_worker.settings import ConfigError

from tests.world import CLIENT_ID, DIRECTORY

VERSION_ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = VERSION_ROOT.parents[3] / "backend" / "src"
GOOD = {
    "tenantId": DIRECTORY,
    "storageAccount": "mediaaccount",
    "container": "customer-media",
}


@pytest.fixture(scope="module")
def template():
    return yaml.safe_load((VERSION_ROOT / "template.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def declaration(template):
    sys.path.insert(0, str(BACKEND_SRC))
    from connectors.domain.declaration import declaration_of

    return declaration_of(template, strict=True)


def test_the_template_parses_with_the_strict_reader(declaration):
    assert declaration.declared is True
    assert [f.name for f in declaration.functions] == ["copy", "report"]
    assert declaration.supports("setup") and declaration.supports("notify")


def test_the_capabilities_are_the_designs_six(template):
    assert template["capabilities"] == ["poll", "notify", "sync", "cleanup", "stats", "setup"]


def test_the_landing_bucket_ingests_with_the_published_s3_package(declaration):
    assert declaration.landing_bucket.ingest_connector == "s3"
    assert declaration.landing_bucket.ingest_version == "1.1.0"
    assert (VERSION_ROOT.parent.parent / "s3" / "1.1.0" / "template.yaml").is_file()


def test_the_source_storage_names_the_container_and_the_account(declaration):
    storage = declaration.source_storage
    assert (storage.provider, storage.bucket, storage.account) == (
        "azure-blob",
        "container",
        "storageAccount",
    )
    assert storage.resolve({"container": "c1", "storageAccount": "acct"}) == {
        "provider": "azure-blob",
        "bucket": "c1",
        "account": "acct",
    }


def test_the_web_identity_audience_is_the_one_entra_expects(declaration):
    assert declaration.identity.web_identity_audience == "api://AzureADTokenExchange"
    assert declaration.token_audience == "api://AzureADTokenExchange"
    import azure_auth

    assert declaration.token_audience == azure_auth.AUDIENCE  # the worker asks for this one


def test_the_setup_block_is_the_designs(declaration):
    setup = declaration.setup
    assert (setup.kind, setup.path, setup.pack) == ("file", "customer/", None)
    assert [(v.name, v.source) for v in setup.values] == [
        ("awsIssuerUrl", "oidc_issuer_url"),
        ("awsRoleArn", "role_arn"),
        ("endpointUrl", "endpoint_url"),
        ("storageAccountName", "setting:storageAccount"),
        ("containerName", "setting:container"),
        ("connectorShortId", "connector_short_id"),
    ]
    assert [(s.name, s.source) for s in setup.secrets] == [("eventKey", "webhook_key")]
    assert list(setup.outputs) == ["clientId"]


def test_the_event_grid_profile_is_named_and_the_platform_makes_the_key_secret(declaration):
    from connectors.domain.declaration import webhook_needs_own_key

    assert declaration.webhook.profile == "azure_event_grid"
    assert declaration.webhook.keys_on_integration is False
    assert webhook_needs_own_key(declaration) is True


def test_every_variable_the_platform_sets_for_the_hooks_is_declared(template, declaration):
    from connectors.domain.webhook_lifecycle import WORKER_VARIABLES

    assert set(WORKER_VARIABLES) <= set(template["environment"]["optional"])
    assert "WEBHOOK_KEY_SECRET_ARN" in WORKER_VARIABLES  # what setup_secret reads


def test_the_fixed_settings_and_the_ones_a_customer_may_change(declaration):
    assert set(declaration.immutable_parameters) == {"tenantId", "storageAccount", "container"}
    names = {p.name for p in declaration.parameters}
    assert names == {
        "tenantId",
        "storageAccount",
        "container",
        "clientId",
        "include",
        "exclude",
        "onSourceDelete",
        "fullSyncSchedule",
        "maxCopyRuns",
        "dedupStrategy",
    }


def test_create_without_a_client_id_is_valid_and_with_one_it_is_kept(declaration):
    assert "clientId" not in declaration.validate_config(GOOD)
    assert declaration.validate_config({**GOOD, "clientId": CLIENT_ID})["clientId"] == CLIENT_ID


@pytest.mark.parametrize(
    "bad",
    [
        {"tenantId": "not-a-guid"},
        {"tenantId": "AAAAAAAA-bbbb-cccc-dddd-eeeeeeeeeeee"},
        {"storageAccount": "Bad_Account"},
        {"storageAccount": "ab"},
        {"container": "UPPER"},
        {"container": "a"},
        {"clientId": "123"},
        {"onSourceDelete": "purge"},
        {"maxCopyRuns": 1},
        {"fullSyncSchedule": "hourly"},
    ],
)
def test_a_setting_the_template_refuses_is_refused_and_the_worker_refuses_the_same(
    declaration, bad
):
    from connectors.domain.declaration import ConfigInvalid

    with pytest.raises(ConfigInvalid):
        declaration.validate_config({**GOOD, **bad})
    with pytest.raises(ConfigError):
        cfg.load(json.dumps({**GOOD, **bad}))


def test_what_the_template_accepts_the_worker_accepts(declaration):
    for extra in ({}, {"clientId": CLIENT_ID}, {"container": "a-b-c"}, {"storageAccount": "a1b"}):
        values = declaration.validate_config({**GOOD, **extra})
        loaded = cfg.load(json.dumps(values))
        assert loaded.container == values["container"]


# ------------------------------------------------------------------ the worker's settings


def test_the_settings_are_read_with_their_defaults():
    loaded = cfg.load(json.dumps(GOOD))
    assert loaded.client_id is None
    assert loaded.settings.source == "mediaaccount/customer-media" == loaded.source
    assert loaded.settings.on_source_delete == "keep" and loaded.settings.max_copy_runs == 8
    assert (loaded.tenant_id, loaded.storage_account) == (DIRECTORY, "mediaaccount")


def test_a_client_id_typed_back_is_read():
    assert cfg.load(json.dumps({**GOOD, "clientId": f" {CLIENT_ID} "})).client_id == CLIENT_ID
    assert cfg.load(json.dumps({**GOOD, "clientId": ""})).client_id is None
    assert cfg.load(json.dumps({**GOOD, "clientId": None})).client_id is None


@pytest.mark.parametrize(
    "raw", [None, "", "not json", "[]", "{}", json.dumps({**GOOD, "tenantId": ""})]
)
def test_an_absent_or_unusable_config_is_a_config_error(raw):
    with pytest.raises(ConfigError):
        cfg.load(raw)


def test_the_short_id_is_the_first_eight_characters():
    assert cfg.short_id("0a1b2c3d-1111-2222-3333-444455556666") == "0a1b2c3d"
