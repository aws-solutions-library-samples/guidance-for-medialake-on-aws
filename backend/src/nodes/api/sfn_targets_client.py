"""Service-to-service client backing the external-sfn-step state machine picker.

Resolves the node's "State Machine" dropdown *without* requiring the pipeline
author to hold any ``integrations:*`` permission. Requests are signed with the
nodes service's own IAM identity (SigV4) and authenticated by the shared custom
authorizer as a SERVICE principal; the caller's tenant travels in the
``X-Tenant-ID`` header so results stay tenant-scoped.

WHY TWO READS AND NOT ONE

The picker offers **every state machine in this account**, by name — that is the
implicit-registry posture: selecting is free, materialising the registration
happens on save, and an administrator revokes afterwards. So the primary read is
``/candidates``.

But ``/candidates`` alone would silently drop targets that are registered and
working yet do not correspond to any machine name by slug — the explicitly
registered ones, including cross-account targets, which cannot appear in a listing
of *this* account's machines. Those keep working and must keep being offerable, so
the registry listing is merged in. A registered target wins on id collision: it is
the row the node will actually resolve at run time.

NEITHER READ EXPOSES AN ARN TO THE AUTHOR

``/candidates`` returns state machine ARNs, and this client deliberately does not
forward them — an option is ``{id, name}``. The author picks a name; the id is a
slug of that name, which is what makes an authored default portable across
installations where a uuid or an ARN would not be.

Mirrors ``connectors_client``: the nodes service calls the owning service's public
API rather than reading its data store, so the domain boundary holds.
"""

import json
import os
import urllib.error
import urllib.request
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

_TIMEOUT_SECONDS = 10


def _signed_get(path: str, tenant_id: str) -> dict[str, Any] | None:
    """SigV4-signed GET against the Integration Service; ``None`` on any failure.

    Failure is a soft outcome by design: the picker degrades to fewer options rather
    than erroring the whole node form, matching the connector options source.
    """
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    url = service_url(ServicePaths.INTEGRATIONS, path)
    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        # Names this caller to the shared custom authorizer's IAM strategy so it
        # resolves to SERVICE#nodes-api (allowedActions must include
        # "integrations:list"). Signed below, as part of the SigV4 canonical
        # headers.
        "X-Source-Service": "nodes-api",
    }

    try:
        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        session = BotocoreSession()
        raw_credentials = session.get_credentials()
        if raw_credentials is None:
            logger.error("No AWS credentials available for SigV4 signing")
            return None
        credentials = raw_credentials.get_frozen_credentials()
        sign_platform_request(
            aws_request, credentials=credentials, region=os.environ.get("AWS_REGION", "us-east-1")
        )

        req = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:  # noqa: S310  # nosec B310
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        logger.error(
            "Integration Service read failed",
            extra={"path": path, "error": str(e)},
        )
        return None


def _field(item: dict[str, Any], *names: str) -> str:
    """First non-empty value among ``names`` — accepts camelCase and snake_case.

    The API boundary converts responses to camelCase, so pinning one spelling would
    make this client correct only until someone read it the other way.
    """
    for name in names:
        value = item.get(name)
        if value:
            return str(value)
    return ""


def list_sfn_target_options(tenant_id: str) -> list[dict[str, str]]:
    """Return state machine options as ``[{"id", "name"}]`` for a tenant.

    ``id`` is the registration id the node stores (a slug of the machine name);
    ``name`` is the state machine name shown to the author. Returns an empty list
    when the API URL is unset or both reads fail, so the node form degrades to an
    empty picker instead of erroring.

    Inactive registered targets are omitted. A deactivated target — an administrator
    having revoked it — is a permanent error at run time, so offering it would invite
    a failure the author cannot diagnose from the canvas. It is also why revocation
    is meaningful: the option disappears rather than silently re-registering.
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning empty SFN target options")
        return []

    options: dict[str, str] = {}

    # Every state machine in this account, offered by name. Ambiguous names (two
    # machines whose names differ only in separators) come back without a target_id
    # because the registration could not be materialised for them; skipping them here
    # keeps the failure out of deploy time.
    candidates_body = _signed_get("integrations/sfn-targets/candidates", tenant_id)
    if candidates_body is not None:
        data = candidates_body.get("data", {})
        items = data.get("candidates", []) if isinstance(data, dict) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            # A machine whose ARN is ALREADY registered is skipped here: the registry
            # read below offers it under the id it is actually registered as.
            #
            # This is not a micro-optimisation, it is a correctness fix. A registered
            # id need not equal the slug of its machine's name — on the reference
            # installation the three targets are `partner-*` while the machines are
            # `partner-demo-*` — so without this the picker would show TWO entries per
            # machine, and choosing the candidate one would mint a second registration
            # for a machine an administrator had already registered: a duplicated IAM
            # statement and a split audit trail, for what looks like the same choice.
            if _field(item, "registeredAs", "registered_as"):
                continue
            target_id = _field(item, "targetId", "target_id")
            name = _field(item, "name") or target_id
            if target_id:
                options[target_id] = name

    # Registered targets, merged in and authoritative on collision: this is the row
    # the node resolves at run time, and it may name a machine that no listing of
    # this account contains (an explicitly registered cross-account target).
    registry_body = _signed_get("integrations/sfn-targets", tenant_id)
    if registry_body is not None:
        data = registry_body.get("data", {})
        items = data.get("targets", []) if isinstance(data, dict) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            target_id = _field(item, "targetId", "target_id")
            if not target_id:
                continue
            if str(item.get("status", "")) != "active":
                options.pop(target_id, None)
                continue
            options[target_id] = _field(item, "name") or target_id

    return [
        {"id": target_id, "name": options[target_id]}
        for target_id in sorted(options, key=lambda k: options[k].lower())
    ]
