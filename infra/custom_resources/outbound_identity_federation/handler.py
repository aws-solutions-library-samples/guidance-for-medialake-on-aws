"""CloudFormation Custom Resource: AWS IAM outbound identity federation for the account.

Some connector types sign in to the customer's cloud with a short-lived token that AWS
itself issues for the connector's role (``sts:GetWebIdentityToken``). That needs
"outbound identity federation" turned on for the AWS account. Turning it on also makes the
account's issuer address, which a customer's template names as the party to trust.

Create and Update
    Make sure the feature is on and read the issuer address. Idempotent: an account that
    already has it on is left as it is, and the address is read back.

Delete
    **Does nothing, on purpose.** The feature is account-wide: other things in the account
    (another stack, another team's workload, a customer's trust that already names this
    issuer) may rely on it. Turning it off on a stack delete, or on a rollback of a stack
    that turned it on, would break them with no way to know. Turning it off is a person's
    decision, made in IAM. This resource never calls ``DisableOutboundWebIdentityFederation``
    and its role is not allowed to.

IAM operations used (API reference, IAM):
    EnableOutboundWebIdentityFederation
        https://docs.aws.amazon.com/IAM/latest/APIReference/API_EnableOutboundWebIdentityFederation.html
        Returns ``IssuerIdentifier``. Fails with ``FeatureEnabled`` (409) when it is already on.
    GetOutboundWebIdentityFederationInfo
        https://docs.aws.amazon.com/IAM/latest/APIReference/API_GetOutboundWebIdentityFederationInfo.html
        Returns ``IssuerIdentifier`` and ``JwtVendingEnabled``. Fails with
        ``FeatureDisabled`` (404) when it is off.

The Lambda runtime's SDK must be new enough to have both operations. When it is not, the
resource fails with a message that says so, rather than a bare ``AttributeError``.

Answer: ``Data.IssuerUrl``, the issuer address (``https://...``).
"""

import logging

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

iam = boto3.client("iam")

#: The two IAM operations, as SDK method names. The role of this function holds exactly the
#: two matching IAM actions and no other.
ENABLE_OPERATION = "enable_outbound_web_identity_federation"
INFO_OPERATION = "get_outbound_web_identity_federation_info"

PHYSICAL_ID = "outbound-web-identity-federation"
MAX_ISSUER_LENGTH = 512


def _require_operations() -> None:
    missing = [op for op in (ENABLE_OPERATION, INFO_OPERATION) if not hasattr(iam, op)]
    if missing:
        raise RuntimeError(
            "The AWS SDK in this function (boto3 "
            f"{boto3.__version__}) has no IAM operation {', '.join(missing)}. "
            "AWS outbound identity federation cannot be turned on from here. Use a "
            "Lambda runtime or a boto3 layer with a newer SDK, or turn the feature on in "
            "IAM yourself and read the issuer address from the same page."
        )


def _error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _info() -> dict | None:
    """The federation info, or ``None`` when the feature is off (``FeatureDisabled``)."""
    try:
        return getattr(iam, INFO_OPERATION)()
    except ClientError as error:
        if _error_code(error) == "FeatureDisabled":
            return None
        raise


def _enabled(info: dict | None) -> bool:
    return bool(info) and info.get("JwtVendingEnabled") is True


def _issuer_of(info: dict | None) -> str:
    issuer = str((info or {}).get("IssuerIdentifier") or "").strip()
    if not issuer.startswith("https://") or len(issuer) > MAX_ISSUER_LENGTH:
        raise RuntimeError(
            "IAM did not answer with a usable issuer address "
            f"(expected https://, at most {MAX_ISSUER_LENGTH} characters)"
        )
    return issuer


def ensure_enabled() -> str:
    """Turn the feature on if it is off and return the account's issuer address."""
    _require_operations()
    info = _info()
    if _enabled(info):
        logger.info("Outbound identity federation is already on; leaving it as it is")
        return _issuer_of(info)
    try:
        getattr(iam, ENABLE_OPERATION)()
        logger.info("Turned on outbound identity federation")
    except ClientError as error:
        # Someone turned it on between the read and the call: the goal is met.
        if _error_code(error) != "FeatureEnabled":
            raise
        logger.info("Outbound identity federation was turned on meanwhile")
    info = _info()
    if not _enabled(info):
        raise RuntimeError("Outbound identity federation is not on after asking IAM to turn it on")
    return _issuer_of(info)


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")
    if request_type == "Delete":
        # Never turned off: the feature is account-wide (see the module docstring).
        logger.info("Delete: leaving outbound identity federation as it is")
        return {"PhysicalResourceId": event.get("PhysicalResourceId") or PHYSICAL_ID}
    issuer = ensure_enabled()
    return {"PhysicalResourceId": PHYSICAL_ID, "Data": {"IssuerUrl": issuer}}
