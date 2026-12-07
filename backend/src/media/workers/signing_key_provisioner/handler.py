"""CloudFormation custom-resource handler: provision the managed-media CloudFront
signing keypair inside AWS.

On Create: generate an RSA-2048 keypair, register the public key as a CloudFront
PublicKey + trusted KeyGroup, and store the private key PEM in the caller-provided
Secrets Manager secret. Returns the public-key id (CloudFront Key-Pair-Id) and the
key-group id so the stack can import the key group into the /media/* behaviors and
publish the Key-Pair-Id to SSM.

The private key is generated in-Lambda and only ever leaves via PutSecretValue —
it never touches local disk or the CloudFormation template.

"""

from __future__ import annotations

import uuid
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

logger = Logger()

_cf_client = None
_sm_client = None


def _log_delete_error(resource_kind: str, identifier: str, exc: Exception) -> None:
    """Log a best-effort teardown failure without wedging stack deletion.

    Deletion is best-effort so an already-deleted resource never blocks teardown,
    but a real failure (permissions, throttling, PublicKeyInUse) must be visible.
    """
    logger.warning(
        "media signing-key teardown: failed to delete %s",
        resource_kind,
        extra={"resource_kind": resource_kind, "identifier": identifier, "error": str(exc)},
    )


def _cloudfront():
    global _cf_client
    if _cf_client is None:
        _cf_client = boto3.client("cloudfront")
    return _cf_client


def _secrets():
    global _sm_client
    if _sm_client is None:
        _sm_client = boto3.client("secretsmanager")
    return _sm_client


def _generate_keypair() -> tuple[str, str]:
    """Return ``(private_pem, public_pem)`` for a fresh RSA-2048 key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )
    return private_pem, public_pem


def _find_key_group_id_by_name(cf: Any, name: str) -> str | None:
    """Return the CloudFront key-group id whose name matches, or None. Paginates."""
    marker = None
    while True:
        kwargs = {"Marker": marker} if marker else {}
        resp = cf.list_key_groups(**kwargs)
        kg_list = resp.get("KeyGroupList", {})
        for item in kg_list.get("Items", []):
            kg = item.get("KeyGroup", {})
            if kg.get("KeyGroupConfig", {}).get("Name") == name:
                return kg.get("Id")
        marker = kg_list.get("NextMarker")
        if not marker:
            return None


def _delete_key_group_by_name(cf: Any, name: str) -> None:
    """Delete a CloudFront key group by name if it exists (best-effort, for collision recovery)."""
    kg_id = _find_key_group_id_by_name(cf, name)
    if not kg_id:
        return
    try:
        etag = cf.get_key_group(Id=kg_id)["ETag"]
        cf.delete_key_group(Id=kg_id, IfMatch=etag)
    except ClientError as exc:
        _log_delete_error("key_group(collision)", name, exc)


def _delete_public_key_by_name(cf: Any, name: str) -> None:
    """Delete a CloudFront public key by name if it exists (best-effort, for collision recovery)."""
    marker = None
    while True:
        kwargs = {"Marker": marker} if marker else {}
        resp = cf.list_public_keys(**kwargs)
        pk_list = resp.get("PublicKeyList", {})
        for item in pk_list.get("Items", []):
            if item.get("Name") == name:
                pk_id = item.get("Id")
                try:
                    etag = cf.get_public_key(Id=pk_id)["ETag"]
                    cf.delete_public_key(Id=pk_id, IfMatch=etag)
                except ClientError as exc:
                    _log_delete_error("public_key(collision)", name, exc)
                return
        marker = pk_list.get("NextMarker")
        if not marker:
            return


def _create_public_key_and_group(
    cf: Any, props: dict[str, Any], public_pem: str
) -> tuple[str, str]:
    """Register the public key + trusted key group and return ``(public_key_id, key_group_id)``."""
    # CallerReference must be unique per create so every create (including a
    # stack replacement or a delete/recreate after a failed create) mints a
    # FRESH CloudFront public key that matches the freshly generated private
    # key we store below. Reusing a stable value (e.g. the secret ARN) would
    # make CloudFront return the pre-existing public key while we store a new
    # private key — silently breaking signing (403).
    caller_ref = str(uuid.uuid4())
    pub = cf.create_public_key(
        PublicKeyConfig={
            "CallerReference": caller_ref,
            "Name": props["PublicKeyName"],
            "EncodedKey": public_pem,
            "Comment": "Media Lake managed-media signing public key (auto-provisioned)",
        }
    )
    public_key_id = pub["PublicKey"]["Id"]
    kg = cf.create_key_group(
        KeyGroupConfig={
            "Name": props["KeyGroupName"],
            "Items": [public_key_id],
            "Comment": "Media Lake managed-media trusted key group (auto-provisioned)",
        }
    )
    return public_key_id, kg["KeyGroup"]["Id"]


def _on_create(props: dict[str, Any]) -> dict[str, Any]:
    private_pem, public_pem = _generate_keypair()
    cf = _cloudfront()
    try:
        public_key_id, key_group_id = _create_public_key_and_group(cf, props, public_pem)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if "AlreadyExists" not in code:
            raise
        # Orphan from a prior failed delete: the deterministic name still exists
        # but its matching private key is gone. Adopting it would reintroduce a
        # signature-mismatch 403, so remove both orphans by name (key group
        # first — a public key can't be deleted while a key group references it)
        # and create a fresh matching pair.
        logger.warning("media signing-key create hit %s; cleaning orphaned resources by name", code)
        _delete_key_group_by_name(cf, props["KeyGroupName"])
        _delete_public_key_by_name(cf, props["PublicKeyName"])
        public_key_id, key_group_id = _create_public_key_and_group(cf, props, public_pem)
    _secrets().put_secret_value(SecretId=props["SecretArn"], SecretString=private_pem)
    return {
        "PhysicalResourceId": public_key_id,
        "Data": {"KeyPairId": public_key_id, "KeyGroupId": key_group_id},
    }


def _on_delete(event: dict[str, Any]) -> dict[str, Any]:
    props = event.get("ResourceProperties", {})
    physical_id = event.get("PhysicalResourceId", "")
    cf = _cloudfront()
    # The key group must be deleted BEFORE the public key it references
    # (CloudFront rejects DeletePublicKey while a key group still references it).
    # CloudFormation only sends the CR's *input* ResourceProperties on Delete —
    # never the response Data — so we resolve the key group by its stable Name
    # (KeyGroupName), not by an id that isn't present on the Delete event.
    key_group_name = props.get("KeyGroupName")
    if key_group_name:
        try:
            kg_id = _find_key_group_id_by_name(cf, key_group_name)
            if kg_id:
                etag = cf.get_key_group(Id=kg_id)["ETag"]
                cf.delete_key_group(Id=kg_id, IfMatch=etag)
        except Exception as exc:  # noqa: BLE001
            _log_delete_error("key_group", key_group_name, exc)
    if physical_id and physical_id != "unset":
        try:
            etag = cf.get_public_key(Id=physical_id)["ETag"]
            cf.delete_public_key(Id=physical_id, IfMatch=etag)
        except Exception as exc:  # noqa: BLE001
            _log_delete_error("public_key", physical_id, exc)
    return {"PhysicalResourceId": physical_id or "unset"}


def on_event(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """cr.Provider on_event entry point."""
    request_type = event.get("RequestType")
    props = event.get("ResourceProperties", {})
    if request_type == "Create":
        return _on_create(props)
    if request_type == "Delete":
        return _on_delete(event)
    # Update (and anything else) is a no-op: the keypair is created once and
    # never rotated in place — key rotation is out of scope for Update.
    return {"PhysicalResourceId": event.get("PhysicalResourceId", "unset")}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Module entry point (matches repo handler naming)."""
    return on_event(event, context)
