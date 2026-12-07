"""CloudFormation Custom Resource: register the app's OAuth callback on the MCP client families.

The MCP client families' Cognito app clients are created by McpAccessStack, before the
UI's CloudFront distribution exists, so at creation their only callback is the OAuth
front's own API URL. The front's sign-in transaction is bound to the browser with a
``__Host-`` cookie set on the public (CloudFront) host, which a callback on the API host
can never see. This resource, which lives in the UI stack and therefore knows the
distribution domain (and the custom domain, when configured), adds
``https://<domain>/oauth/callback`` to each family client once both exist, and removes
it on delete.

Read-modify-write on ``UpdateUserPoolClient``: that call replaces the whole client, so
every current setting is read first and sent back unchanged apart from ``CallbackURLs``.
Idempotent, and never removes a callback it did not add.

Properties:
    UserPoolId: the pool.
    ClientIds: list of app client ids (the families).
    CallbackUrls: list of ``https://`` callback URLs to add.
"""

from __future__ import annotations

import logging

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

cognito = boto3.client("cognito-idp")

#: Fields DescribeUserPoolClient returns that UpdateUserPoolClient does not accept.
_READ_ONLY = {"ClientId", "UserPoolId", "ClientSecret", "LastModifiedDate", "CreationDate"}


def _update(user_pool_id: str, client_id: str, add: list[str], remove: list[str]) -> None:
    current = cognito.describe_user_pool_client(UserPoolId=user_pool_id, ClientId=client_id)[
        "UserPoolClient"
    ]
    urls = list(current.get("CallbackURLs") or [])
    for u in remove:
        urls = [x for x in urls if x != u]
    for u in add:
        if u not in urls:
            urls.append(u)
    params = {k: v for k, v in current.items() if k not in _READ_ONLY}
    params["CallbackURLs"] = urls
    cognito.update_user_pool_client(UserPoolId=user_pool_id, ClientId=client_id, **params)
    logger.info("Updated callbacks", extra={"client_id": client_id, "count": len(urls)})


def handler(event, _context):
    props = event["ResourceProperties"]
    pool, clients, urls = props["UserPoolId"], list(props["ClientIds"]), list(props["CallbackUrls"])
    request = event["RequestType"]
    old = (event.get("OldResourceProperties") or {}) if request == "Update" else {}
    stale = [u for u in (old.get("CallbackUrls") or []) if u not in urls]
    for client_id in clients:
        if request == "Delete":
            _update(pool, client_id, add=[], remove=urls)
        else:
            _update(pool, client_id, add=urls, remove=stale)
    return {"PhysicalResourceId": f"mcp-callbacks-{pool}", "Data": {"Count": len(clients)}}
