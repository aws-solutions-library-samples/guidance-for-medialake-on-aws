"""The customer-side setup of a connector whose type declares ``setup``.

GET  /connectors/<connector_id>/setup        the steps and values to show the customer
GET  /connectors/<connector_id>/setup/template  the type's customer file with Media Lake's
                                                values filled in (kind ``file`` only)
POST /connectors/<connector_id>/setup/check  ask the worker to check the customer's side
POST /connectors/<connector_id>/setup/secret make a NEW setup key and answer it once

A ``setup`` type ends provisioning in ``awaiting_setup``. The customer deploys their side
from the view, types back the settings the declaration names as ``outputs``, and presses
Check connection. A passing check on an ``awaiting_setup`` connector activates it through
the code a resume runs (:func:`routes.manage_toggle.toggle_record`); a failing check, a
worker error or an answer in the wrong shape changes nothing. On an ``active`` connector
the check only reports.

The routes name no connector type: everything comes from the declaration of the version
the connector runs.
"""

from __future__ import annotations

import json
import os
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

from aws_lambda_powertools.event_handler import Response
from aws_lambda_powertools.metrics import MetricUnit
from domain import webhook_lifecycle as hooks
from domain.naming import ConnectorResourceNames
from domain.provisioning import AWAITING_SETUP_STATUS
from domain.setup_check import WARN, SetupCheck
from domain.setup_template import (
    SETUP_TEMPLATE_INVALID,
    SetupTemplateInvalid,
    fill_arm_template,
    parse_template,
)
from domain.setup_view import TEMPLATE_PUBLISHED_FACT, SetupViewInvalid, setup_view
from infra.deployment_facts import outbound_oidc_issuer_url
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import NotFoundError
from shared_utilities.trace_capture import omit_response_body

from handler import (
    app,
    bare_version,
    declaration_for,
    logger,
    metrics,
    provisioner,
    repository,
    tracer,
)
from provisioning_guard import refuse_while_provisioning
from routes.manage_toggle import toggle_record
from setup_flow import (
    SETUP_NOT_SUPPORTED,
    SETUP_UNAVAILABLE,
    SetupCheckRefused,
    SetupSecretRefused,
    TemplateNotPublished,
    TemplateReadFailed,
    not_supported,
    read_published_template,
    run_setup_check,
    run_setup_secret,
    template_is_published,
)

#: The repository and ref a ``git`` template is read from (the contract between the two
#: halves of the build: Appendix A.6 of the design).
DEFAULT_TEMPLATE_REPO = "aws-solutions-library-samples/guidance-for-medialake-on-aws"
DEFAULT_TEMPLATE_REF = "v2-beta"

#: The fact that comes from the deployment, not from the connector (design A.9): the
#: issuer address of AWS outbound identity federation. The stack writes it to a parameter
#: only when the deployment turned the feature on (``infra.deployment_facts``).
OIDC_ISSUER_FACT = "oidc_issuer_url"
MAX_ISSUER_LENGTH = 512

#: A setup whose customer template is a file the platform serves (not a repository path).
FILE_KIND = "file"
SETUP_TEMPLATE_READ_FAILED = "SETUP_TEMPLATE_READ_FAILED"
_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def _download_name(item: dict, short_id: str) -> str:
    """``medialake-<type>-<shortId>.json`` with anything outside ``[A-Za-z0-9._-]`` replaced."""
    connector_type = _FILENAME_UNSAFE.sub("-", str(item.get("connector_type") or "connector"))
    return f"medialake-{connector_type}-{_FILENAME_UNSAFE.sub('-', short_id)}.json"


def _catalog_entry(item: dict):
    """The catalog version the connector runs, or ``None``."""
    version = bare_version(item.get("deployed_version"))
    connector_type = item.get("connector_type")
    if not (connector_type and version):
        return None
    return repository.get_version_from_catalog(connector_type, version)


def outbound_issuer() -> str:
    """The deployment's outbound OIDC issuer address, or ``""`` when absent or malformed.

    It must be an ``https://`` address with a host, at most 512 characters, with no
    whitespace. Anything else is treated as "not turned on": a customer template must
    never be given a half-formed trust address.
    """
    value = outbound_oidc_issuer_url()
    if not value or len(value) > MAX_ISSUER_LENGTH or any(c.isspace() for c in value):
        return ""
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname:
        return ""
    return value


def _facts(item: dict) -> dict[str, str]:
    """What the platform knows about this connector, for the ``from`` list.

    Only facts that exist are present; a value that needs a missing one makes the view
    refuse (:class:`SetupViewInvalid`) rather than show an empty value to the customer.
    """
    facts: dict[str, str] = {
        "connector_short_id": ConnectorResourceNames.short_id(item["connector_id"]),
        "template_repo": os.environ.get("CONNECTOR_TEMPLATE_REPO", DEFAULT_TEMPLATE_REPO),
        "template_ref": os.environ.get("CONNECTOR_TEMPLATE_REF", DEFAULT_TEMPLATE_REF),
    }
    issuer = outbound_issuer()
    if issuer:
        facts[OIDC_ISSUER_FACT] = issuer
    account = os.environ.get("AWS_ACCOUNT_ID") or getattr(provisioner, "account_id", "")
    if account:
        facts["aws_account_id"] = str(account)
    region = os.environ.get("AWS_REGION", "")
    if region:
        facts["aws_region"] = region
    role_arn = str(item.get("connector_role_arn") or "")
    if role_arn:
        facts["role_arn"] = role_arn
        facts["role_name"] = role_arn.rsplit("/", 1)[-1]
    endpoint = item.get(hooks.ENDPOINT_URL_FIELD)
    if isinstance(endpoint, str) and endpoint:
        facts["endpoint_url"] = endpoint
    version = bare_version(item.get("deployed_version"))
    if item.get("connector_type") and version:
        facts["template_dir"] = f"extensions/connectors/{item['connector_type']}/{version}"
    return facts


def _missing_issuer(declaration, facts: dict[str, str]):
    """The 409 for a declaration that needs the issuer address when the deployment has none."""
    if OIDC_ISSUER_FACT in facts:
        return None
    if any(v.source == OIDC_ISSUER_FACT for v in declaration.setup.values):
        return error_response(
            409,
            SETUP_UNAVAILABLE,
            "This connector's setup needs the address of AWS's outbound identity "
            "federation issuer. This deployment has not turned on AWS outbound identity "
            "federation (or its issuer address is not a valid https:// address), so the "
            "setup cannot be shown yet. Ask the Media Lake administrator to enable it.",
        )
    return None


def _owned(connector_id: str, tenant_id: str) -> dict:
    """The tenant's connector, or 404 (another tenant's connector is not found)."""
    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    return item


@app.get("/connectors/<connector_id>/setup")
@tracer.capture_method
def get_setup(connector_id: str):
    """The steps and values the customer needs to set up their side of a connector."""
    ctx = get_current_context()
    metrics.add_metric(name="GetConnectorSetup", unit=MetricUnit.Count, value=1)
    item = _owned(connector_id, ctx.tenant_id)
    declaration = declaration_for(item)
    if declaration.setup is None:
        return not_supported(item)
    facts = _facts(item)
    if refusal := _missing_issuer(declaration, facts):
        return refusal
    if declaration.setup.kind == FILE_KIND:
        entry = _catalog_entry(item)
        facts[TEMPLATE_PUBLISHED_FACT] = (
            "true" if entry is not None and template_is_published(entry) else "false"
        )
    try:
        view = setup_view(item, declaration, facts)
    except SetupViewInvalid as err:
        return error_response(409, SETUP_UNAVAILABLE, f"The setup is not ready: {err}")
    return json_response(view)


@app.get("/connectors/<connector_id>/setup/template")
@tracer.capture_method
def get_setup_template(connector_id: str):
    """The type's customer template (kind ``file``) with Media Lake's values filled in.

    The answer is the JSON document itself, as a download. It holds the declaration's
    values and no secret: a secret parameter keeps no default.
    """
    ctx = get_current_context()
    metrics.add_metric(name="GetConnectorSetupTemplate", unit=MetricUnit.Count, value=1)
    item = _owned(connector_id, ctx.tenant_id)
    declaration = declaration_for(item)
    if declaration.setup is None:
        return not_supported(item)
    if declaration.setup.kind != FILE_KIND:
        return error_response(
            409,
            SETUP_NOT_SUPPORTED,
            f"Connector type {item.get('connector_type')!r} has no downloadable template",
        )
    facts = _facts(item)
    if refusal := _missing_issuer(declaration, facts):
        return refusal
    entry = _catalog_entry(item)
    if entry is None:
        return error_response(409, SETUP_UNAVAILABLE, "The connector's version is not published")
    try:
        raw = read_published_template(entry)
    except TemplateNotPublished:
        return error_response(
            409, SETUP_UNAVAILABLE, "This connector's version published no customer template"
        )
    except TemplateReadFailed:
        return error_response(
            502, SETUP_TEMPLATE_READ_FAILED, "The customer template could not be read"
        )
    facts[TEMPLATE_PUBLISHED_FACT] = "true"
    try:
        view = setup_view(item, declaration, facts)
        document = fill_arm_template(
            parse_template(raw),
            {v["name"]: v["value"] for v in view["values"]},
            secrets=[s.name for s in declaration.setup.secrets],
        )
    except SetupViewInvalid as err:
        return error_response(409, SETUP_UNAVAILABLE, f"The setup is not ready: {err}")
    except SetupTemplateInvalid as err:
        logger.error(
            "The published customer template cannot be filled in",
            extra={"connector_id": connector_id, "reason": str(err)},
        )
        return error_response(
            500, SETUP_TEMPLATE_INVALID, "The connector's customer template is not valid"
        )
    return Response(
        status_code=200,
        content_type="application/json",
        body=json.dumps(document, indent=2),
        headers={
            "Content-Disposition": (
                f'attachment; filename="{_download_name(item, facts["connector_short_id"])}"'
            ),
            "Cache-Control": "no-store",
        },
    )


@app.post("/connectors/<connector_id>/setup/check")
@tracer.capture_method
def check_setup(connector_id: str):
    """Check the customer's side. A pass on an ``awaiting_setup`` connector activates it."""
    ctx = get_current_context()
    metrics.add_metric(name="CheckConnectorSetup", unit=MetricUnit.Count, value=1)
    item = _owned(connector_id, ctx.tenant_id)
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    if declaration_for(item).setup is None:
        return not_supported(item)
    try:
        result = run_setup_check(item)
    except SetupCheckRefused as refused:
        return refused.response
    status = item.get("status")
    checks = [c.as_wire() for c in result.checks]
    if result.passed and status == AWAITING_SETUP_STATUS:
        activated = toggle_record(item, tenant_id=ctx.tenant_id, user_id=ctx.user_id, enabled=True)
        if activated.status_code != 200:
            # The activation was refused or failed: nothing changed, and its answer says why.
            return activated
        status = "active"
        logger.info("Connector activated by its setup check", extra={"connector_id": connector_id})
        if declaration_for(item).landing_bucket is not None:
            # The first pass counts (E19): one ``count`` sync, started by the system. A
            # failure to start it never undoes the activation.
            warning = _start_first_count(connector_id, ctx.tenant_id)
            if warning is not None:
                checks.append(warning.as_wire())
    return json_response({"passed": result.passed, "checks": checks, "status": status})


def _audit_secret_request(ctx, connector_id: str, name: str | None, outcome: str) -> None:
    """One audit line for a request to make a setup key. Never the value.

    ``name`` is logged only when it is one the type declares: a name the caller typed that
    matches nothing is not copied into the log.
    """
    logger.info(
        "Connector setup secret requested",
        extra={
            "audit": "connector_setup_secret",
            "user_id": ctx.user_id,
            "tenant_id": ctx.tenant_id,
            "connector_id": connector_id,
            "secret_name": name,
            "outcome": outcome,
        },
    )


def _requested_secret_name(declared: list[str]) -> str | None:
    """The ``name`` in the request body when it is one of ``declared``, else ``None``.

    Raises ``ValueError`` for a body that is not JSON.
    """
    body = app.current_event.json_body
    name = body.get("name") if isinstance(body, dict) else None
    return name if isinstance(name, str) and name in declared else None


@app.post("/connectors/<connector_id>/setup/secret")
@tracer.capture_method(capture_response=False)
def make_setup_secret(connector_id: str):
    """Make a NEW setup key for a secret the type declares, and answer it once (design A.10).

    The worker makes the key and stores it in the connector's key secret; this route only
    asks. A stored key is never read back, so the answer is the only time a person sees it:
    ``Cache-Control: no-store``, and no log, trace, metric, record or error holds it. The
    tracer's response capture is off for this route, and the API stage logs no body for it
    (``ApiGateway.NO_DATA_TRACE_ROUTE_METHODS``).
    """
    # First, before anything can fail: the function's redacted trace summary masks by key
    # name and would not know the key under ``value``, so this answer stays out of it.
    omit_response_body()
    ctx = get_current_context()
    metrics.add_metric(name="CreateConnectorSetupSecret", unit=MetricUnit.Count, value=1)
    item = _owned(connector_id, ctx.tenant_id)
    if (blocked := refuse_while_provisioning(item)) is not None:
        _audit_secret_request(ctx, connector_id, None, "provisioning")
        return blocked
    declaration = declaration_for(item)
    if declaration.setup is None:
        _audit_secret_request(ctx, connector_id, None, "not_supported")
        return not_supported(item)
    declared = [s.name for s in declaration.setup.secrets]
    try:
        name = _requested_secret_name(declared)
    except ValueError:
        _audit_secret_request(ctx, connector_id, None, "bad_body")
        return error_response(
            400, "VALIDATION_ERROR", "The request body must be JSON", field="body"
        )
    if name is None:
        _audit_secret_request(ctx, connector_id, None, "not_supported")
        return error_response(
            409,
            SETUP_NOT_SUPPORTED,
            f"Connector type {item.get('connector_type')!r} declares no setup secret of that name",
        )
    try:
        secret = run_setup_secret(item, name)
    except SetupSecretRefused as refused:
        _audit_secret_request(ctx, connector_id, name, refused.outcome)
        return refused.response
    _audit_secret_request(ctx, connector_id, name, "made")
    response = json_response(secret.as_wire(), convert_case=False)
    response.headers["Cache-Control"] = "no-store"
    return response


#: Who starts the first count: the system, not the person who pressed Check connection.
SYSTEM_USER = "system"
COUNT_MODE = "count"
COUNT_CHECK_NAME = "count"
COUNT_NOT_STARTED = "COUNT_NOT_STARTED"


def _start_first_count(connector_id: str, tenant_id: str) -> SetupCheck | None:
    """Start one ``count`` sync of a connector the setup check has just activated.

    The same code path as ``POST /connectors/{id}/sync`` with ``mode: count``
    (``routes.manage_sync._start_sync``), triggered by ``system``. ``None`` when it started.
    A failure is logged and answered as a warning check row named ``count``; the connector
    stays active.
    """
    from routes.manage_sync import _start_sync  # noqa: PLC0415 — one route module calls another

    try:
        fresh = repository.get_connector(connector_id, tenant_id)
        if fresh is None:
            raise LookupError("the connector is gone")
        system = SimpleNamespace(tenant_id=tenant_id, user_id=SYSTEM_USER, email=None)
        _start_sync(fresh, system, mode=COUNT_MODE)
    except Exception as exc:  # noqa: BLE001 — the activation stands; the count is retried by a person
        logger.warning(
            "The first count could not be started",
            extra={"connector_id": connector_id, "error": f"{type(exc).__name__}: {exc}"},
        )
        return SetupCheck(
            name=COUNT_CHECK_NAME,
            status=WARN,
            code=COUNT_NOT_STARTED,
            message="The connector is active, but counting its objects could not be started. "
            "Start the count again from the connector's page.",
        )
    return None
