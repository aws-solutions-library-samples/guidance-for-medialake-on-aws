#!/usr/bin/env python3
"""Rotate an agents platform client secret, without a secret in a shell.

The agents service holds three Cognito client-credentials clients, ``runtime``,
``gateway`` and ``external-gateway``. Each client's secret is copied at deploy
time into its own Secrets Manager secret, ``{prefix}-{env}-agents-{key}-client``,
which is what every consumer reads. A later deploy never overwrites a rotated
value: the copy writes only when the client id or the secret ARN changes.

Rotation is two steps, an access-token lifetime (1 hour) apart:

    start   add a second secret to the app client (AddUserPoolClientSecret) and
            write it to the client's Secrets Manager secret (PutSecretValue).
            Tokens minted with the old secret keep working until they expire.
    finish  delete every other secret on the app client (DeleteUserPoolClientSecret),
            keeping the newest.

The secret value exists only in this process and in the two API calls. Only
secret ids and SSM paths are printed.

Usage:
    scripts/rotate-agents-client-secret.py start  --profile <profile> --prefix m2 --env dev --client gateway
    # wait one hour; for a gateway client, check the next gateway call gets a token
    scripts/rotate-agents-client-secret.py finish --profile <profile> --prefix m2 --env dev --client gateway
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

CLIENTS = ("runtime", "gateway", "external-gateway")
#: Cognito holds at most two secrets on one app client.
MAX_SECRETS = 2


class RotationError(Exception):
    """A refusal the operator can act on; the message says what to do."""


def _param(ssm: Any, name: str) -> str:
    return ssm.get_parameter(Name=name)["Parameter"]["Value"]


def _resolve(ssm: Any, prefix: str, env: str, client: str) -> tuple[str, str, str]:
    if client not in CLIENTS:
        raise RotationError(f"unknown client {client!r}; expected one of {', '.join(CLIENTS)}")
    base = f"/{prefix}/{env}"
    return (
        _param(ssm, f"{base}/auth/user-pool-id"),
        _param(ssm, f"{base}/agents/clients/{client}/client-id"),
        _param(ssm, f"{base}/agents/clients/{client}/secret-arn"),
    )


def _secrets(cognito: Any, pool_id: str, client_id: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        page = cognito.list_user_pool_client_secrets(
            UserPoolId=pool_id, ClientId=client_id, **({"NextToken": token} if token else {})
        )
        found.extend(page.get("ClientSecrets", []))
        token = page.get("NextToken")
        if not token:
            return sorted(found, key=lambda s: s.get("ClientSecretCreateDate"))


def start(*, ssm: Any, cognito: Any, secrets: Any, prefix: str, env: str, client: str) -> str:
    pool_id, client_id, secret_arn = _resolve(ssm, prefix, env, client)
    if len(_secrets(cognito, pool_id, client_id)) >= MAX_SECRETS:
        raise RotationError(
            "the client already has two secrets; run `finish` first (an earlier rotation did not end)"
        )
    added = cognito.add_user_pool_client_secret(UserPoolId=pool_id, ClientId=client_id)[
        "ClientSecretDescriptor"
    ]
    secrets.put_secret_value(SecretId=secret_arn, SecretString=added["ClientSecretValue"])
    print(f"added client secret {added['ClientSecretId']} and stored it in {secret_arn}")
    print("wait one access-token lifetime (1 hour), then run `finish`")
    return str(added["ClientSecretId"])


def finish(*, ssm: Any, cognito: Any, prefix: str, env: str, client: str) -> list[str]:
    pool_id, client_id, _ = _resolve(ssm, prefix, env, client)
    current = _secrets(cognito, pool_id, client_id)
    stale = [s["ClientSecretId"] for s in current[:-1]]
    for secret_id in stale:
        cognito.delete_user_pool_client_secret(
            UserPoolId=pool_id, ClientId=client_id, ClientSecretId=secret_id
        )
        print(f"deleted client secret {secret_id}")
    if not stale:
        print("the client has one secret; nothing to delete")
    return stale


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("step", choices=("start", "finish"))
    ap.add_argument("--profile", required=True)
    ap.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--client", required=True, choices=CLIENTS)
    args = ap.parse_args()

    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    common = {
        "ssm": session.client("ssm"),
        "cognito": session.client("cognito-idp"),
        "prefix": args.prefix,
        "env": args.env,
        "client": args.client,
    }
    try:
        if args.step == "start":
            start(secrets=session.client("secretsmanager"), **common)
        else:
            finish(**common)
    except RotationError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
