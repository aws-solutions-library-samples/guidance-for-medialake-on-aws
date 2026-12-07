"""The agents client-secret copy custom resource.

Create copies the Cognito client secret into the platform secret. Update
writes only when the client id or the secret ARN changed. Delete does
nothing. No answer carries data and no log line carries the value.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

HANDLER = (
    Path(__file__).resolve().parents[3]
    / "custom_resources"
    / "agents_client_secret_copy"
    / "handler.py"
)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        idp = boto3.client("cognito-idp")
        pool = idp.create_user_pool(PoolName="p")["UserPool"]["Id"]
        clients = [
            idp.create_user_pool_client(UserPoolId=pool, ClientName=f"c{i}", GenerateSecret=True)[
                "UserPoolClient"
            ]
            for i in range(2)
        ]
        sm = boto3.client("secretsmanager")
        secrets = [
            sm.create_secret(Name=f"s{i}", SecretString="placeholder")["ARN"] for i in range(2)
        ]
        spec = importlib.util.spec_from_file_location("_secret_copy_handler", HANDLER)
        module = importlib.util.module_from_spec(spec)
        sys.modules["_secret_copy_handler"] = module
        spec.loader.exec_module(module)
        yield {
            "handler": module.handler,
            "pool": pool,
            "clients": clients,
            "secrets": secrets,
            "sm": sm,
        }


def _props(env, client=0, secret=0):
    return {
        "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:x",
        "UserPoolId": env["pool"],
        "ClientId": env["clients"][client]["ClientId"],
        "SecretArn": env["secrets"][secret],
    }


def _value(env, secret=0):
    return env["sm"].get_secret_value(SecretId=env["secrets"][secret])["SecretString"]


def test_create_copies_the_client_secret(env, caplog):
    caplog.set_level(logging.DEBUG)
    props = _props(env)

    answer = env["handler"]({"RequestType": "Create", "ResourceProperties": props}, None)

    secret = env["clients"][0]["ClientSecret"]
    assert _value(env) == secret
    assert answer == {"PhysicalResourceId": f"{props['SecretArn']}|{props['ClientId']}"}
    assert secret not in caplog.text


def test_update_with_nothing_changed_writes_nothing(env):
    props = _props(env)
    created = env["handler"]({"RequestType": "Create", "ResourceProperties": props}, None)
    # A rotation by runbook: the secret now holds another value.
    env["sm"].put_secret_value(SecretId=props["SecretArn"], SecretString="rotated")

    answer = env["handler"](
        {
            "RequestType": "Update",
            "PhysicalResourceId": created["PhysicalResourceId"],
            "ResourceProperties": {
                **props,
                "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:y",
            },
            "OldResourceProperties": props,
        },
        None,
    )

    assert _value(env) == "rotated"
    assert answer == {"PhysicalResourceId": created["PhysicalResourceId"]}


def test_update_with_a_new_client_writes_its_secret(env):
    old = _props(env, client=0)
    created = env["handler"]({"RequestType": "Create", "ResourceProperties": old}, None)
    new = _props(env, client=1)

    answer = env["handler"](
        {
            "RequestType": "Update",
            "PhysicalResourceId": created["PhysicalResourceId"],
            "ResourceProperties": new,
            "OldResourceProperties": old,
        },
        None,
    )

    assert _value(env) == env["clients"][1]["ClientSecret"]
    assert answer == {"PhysicalResourceId": f"{new['SecretArn']}|{new['ClientId']}"}


def test_update_with_a_new_secret_writes_into_it(env):
    old = _props(env, secret=0)
    created = env["handler"]({"RequestType": "Create", "ResourceProperties": old}, None)
    new = _props(env, secret=1)

    answer = env["handler"](
        {
            "RequestType": "Update",
            "PhysicalResourceId": created["PhysicalResourceId"],
            "ResourceProperties": new,
            "OldResourceProperties": old,
        },
        None,
    )

    assert _value(env, secret=1) == env["clients"][0]["ClientSecret"]
    assert answer["PhysicalResourceId"] == f"{new['SecretArn']}|{new['ClientId']}"


def test_delete_does_nothing(env):
    props = _props(env)
    created = env["handler"]({"RequestType": "Create", "ResourceProperties": props}, None)

    answer = env["handler"](
        {
            "RequestType": "Delete",
            "PhysicalResourceId": created["PhysicalResourceId"],
            "ResourceProperties": props,
        },
        None,
    )

    assert answer == {"PhysicalResourceId": created["PhysicalResourceId"]}
    assert _value(env) == env["clients"][0]["ClientSecret"]


def test_a_missing_property_fails(env):
    props = _props(env)
    del props["SecretArn"]
    with pytest.raises(ValueError, match="SecretArn"):
        env["handler"]({"RequestType": "Create", "ResourceProperties": props}, None)


def test_a_json_key_writes_the_secret_as_json(env):
    """An EXTERNAL OAuth2 credential provider reads a secret by jsonKey,
    so the gateway clients' secrets hold {"clientSecret": value}."""
    import json

    props = {**_props(env), "JsonKey": "clientSecret"}
    env["handler"]({"RequestType": "Create", "ResourceProperties": props}, None)
    assert json.loads(_value(env)) == {"clientSecret": env["clients"][0]["ClientSecret"]}


def test_adding_a_json_key_rewrites_the_secret(env):
    import json

    old = _props(env)
    env["handler"]({"RequestType": "Create", "ResourceProperties": old}, None)
    assert _value(env) == env["clients"][0]["ClientSecret"]
    new = {**old, "JsonKey": "clientSecret"}
    env["handler"](
        {
            "RequestType": "Update",
            "ResourceProperties": new,
            "OldResourceProperties": old,
            "PhysicalResourceId": "p",
        },
        None,
    )
    assert json.loads(_value(env)) == {"clientSecret": env["clients"][0]["ClientSecret"]}
