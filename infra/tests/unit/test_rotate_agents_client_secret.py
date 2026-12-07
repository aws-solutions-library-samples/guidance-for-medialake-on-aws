"""The platform client-secret rotation (Q7 A; deploy guide "Rotate a platform client secret").

``start`` adds a second secret to the Cognito app client and writes it to the
client's Secrets Manager secret; ``finish`` deletes every other client secret
once cached tokens have aged out. No secret is printed or passed through a shell.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "rotate-agents-client-secret.py"


@pytest.fixture(scope="module")
def rot():
    spec = importlib.util.spec_from_file_location("rotate_agents_client_secret", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _Ssm:
    def __init__(self, values):
        self.values = values

    def get_parameter(self, Name):  # noqa: N803 - boto3 shape
        return {"Parameter": {"Value": self.values[Name]}}


class _Cognito:
    def __init__(self, secrets):
        self.secrets = list(secrets)  # [(id, value)]
        self.deleted = []

    def list_user_pool_client_secrets(self, UserPoolId, ClientId, **_):  # noqa: N803
        assert (UserPoolId, ClientId) == ("pool-1", "client-1")
        return {
            "ClientSecrets": [
                {"ClientSecretId": i, "ClientSecretCreateDate": n}
                for n, (i, _v) in enumerate(self.secrets)
            ]
        }

    def add_user_pool_client_secret(self, UserPoolId, ClientId):  # noqa: N803
        new = (f"sec-{len(self.secrets) + 1}", "NEW-VALUE")
        self.secrets.append(new)
        return {"ClientSecretDescriptor": {"ClientSecretId": new[0], "ClientSecretValue": new[1]}}

    def delete_user_pool_client_secret(self, UserPoolId, ClientId, ClientSecretId):  # noqa: N803
        self.deleted.append(ClientSecretId)
        self.secrets = [s for s in self.secrets if s[0] != ClientSecretId]


class _Secrets:
    def __init__(self, value):
        self.value = value
        self.writes = []

    def put_secret_value(self, SecretId, SecretString):  # noqa: N803
        self.writes.append(SecretId)
        self.value = SecretString

    def get_secret_value(self, SecretId):  # noqa: N803
        return {"SecretString": self.value}


def _ssm():
    return _Ssm(
        {
            "/m2/dev/auth/user-pool-id": "pool-1",
            "/m2/dev/agents/clients/gateway/client-id": "client-1",
            "/m2/dev/agents/clients/gateway/secret-arn": "arn:secret:gateway",
        }
    )


def test_start_adds_a_secret_and_stores_it(rot, capsys):
    cognito, secrets = _Cognito([("sec-1", "OLD")]), _Secrets("OLD")
    rot.start(
        ssm=_ssm(), cognito=cognito, secrets=secrets, prefix="m2", env="dev", client="gateway"
    )

    assert secrets.writes == ["arn:secret:gateway"]
    assert secrets.value == "NEW-VALUE"
    assert len(cognito.secrets) == 2
    out = capsys.readouterr().out
    assert "NEW-VALUE" not in out and "OLD" not in out
    assert "sec-2" in out


def test_start_refuses_when_the_client_already_has_two_secrets(rot):
    cognito = _Cognito([("sec-1", "A"), ("sec-2", "B")])
    with pytest.raises(rot.RotationError, match="finish"):
        rot.start(
            ssm=_ssm(),
            cognito=cognito,
            secrets=_Secrets("B"),
            prefix="m2",
            env="dev",
            client="gateway",
        )


def test_finish_keeps_only_the_newest_secret(rot):
    cognito = _Cognito([("sec-1", "OLD"), ("sec-2", "NEW-VALUE")])
    rot.finish(ssm=_ssm(), cognito=cognito, prefix="m2", env="dev", client="gateway")
    assert cognito.deleted == ["sec-1"]


def test_finish_with_one_secret_deletes_nothing(rot):
    cognito = _Cognito([("sec-1", "ONLY")])
    rot.finish(ssm=_ssm(), cognito=cognito, prefix="m2", env="dev", client="gateway")
    assert cognito.deleted == []


def test_an_unknown_client_key_is_refused(rot):
    with pytest.raises(rot.RotationError, match="client"):
        rot.start(
            ssm=_ssm(),
            cognito=_Cognito([]),
            secrets=_Secrets(""),
            prefix="m2",
            env="dev",
            client="nope",
        )
