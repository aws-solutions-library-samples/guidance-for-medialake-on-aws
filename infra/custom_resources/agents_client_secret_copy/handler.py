"""Copy an agents Cognito client's secret into its platform secret.

One custom resource per platform client,
with properties ``UserPoolId``, ``ClientId`` and ``SecretArn``:

* **Create** reads the client secret with ``DescribeUserPoolClient`` and writes
  it with ``PutSecretValue``. The physical id is ``{SecretArn}|{ClientId}``.
* **Update** writes only when the client id, the secret ARN or ``JsonKey`` differs from
  ``OldResourceProperties``: a replaced client, or a replaced secret that holds
  only CloudFormation's placeholder. Any other Update does nothing, so a value
  rotated by runbook survives later deploys.
* **Delete** does nothing; the secret resource's own delete handles it.

No answer carries data, and no log line carries the value.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
# botocore logs response bodies at DEBUG, and DescribeUserPoolClient's body is
# the secret. Pin the SDK loggers so no log level setting can print it.
for _name in ("botocore", "boto3", "urllib3"):
    logging.getLogger(_name).setLevel(logging.WARNING)

_REQUIRED = ("UserPoolId", "ClientId", "SecretArn")


def _props(event: dict[str, Any]) -> dict[str, str]:
    props = event.get("ResourceProperties") or {}
    missing = [k for k in _REQUIRED if not props.get(k)]
    if missing:
        raise ValueError(f"missing properties: {', '.join(missing)}")
    out = {k: props[k] for k in _REQUIRED}
    # Optional: write {"<JsonKey>": secret}, the form an EXTERNAL AgentCore
    # OAuth2 credential provider reads by jsonKey.
    out["JsonKey"] = str(props.get("JsonKey") or "")
    return out


def _copy(props: dict[str, str]) -> None:
    client = boto3.client("cognito-idp").describe_user_pool_client(
        UserPoolId=props["UserPoolId"], ClientId=props["ClientId"]
    )["UserPoolClient"]
    secret = client.get("ClientSecret")
    if not secret:
        raise ValueError(f"client {props['ClientId']} has no secret")
    value = json.dumps({props["JsonKey"]: secret}) if props.get("JsonKey") else secret
    boto3.client("secretsmanager").put_secret_value(SecretId=props["SecretArn"], SecretString=value)
    logger.info("Copied the secret of client %s into its platform secret", props["ClientId"])


def handler(event: dict[str, Any], _context: Any) -> dict[str, str]:
    request_type = event.get("RequestType", "Create")
    if request_type == "Delete":
        return {"PhysicalResourceId": event.get("PhysicalResourceId", "")}

    props = _props(event)
    physical_id = f"{props['SecretArn']}|{props['ClientId']}"
    if request_type == "Update":
        old = event.get("OldResourceProperties") or {}
        if (
            old.get("ClientId") == props["ClientId"]
            and old.get("SecretArn") == props["SecretArn"]
            and str(old.get("JsonKey") or "") == props["JsonKey"]
        ):
            logger.info("Client and secret unchanged; nothing to copy")
            return {"PhysicalResourceId": event.get("PhysicalResourceId") or physical_id}

    _copy(props)
    return {"PhysicalResourceId": physical_id}
