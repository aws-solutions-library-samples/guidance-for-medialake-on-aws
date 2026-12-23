"""Asking a connector's worker to ``check_setup``, and what the platform does with the answer.

Shared by ``POST /connectors/{id}/setup/check`` (which may activate the connector) and
``POST /connectors/{id}/test`` (which only reports), so both read the worker's answer the
same way: through :func:`domain.setup_check.parse_setup_check`, and as a 502 with a stable
code when the worker cannot answer or answers in a shape the platform does not accept.
"""

from __future__ import annotations

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.setup_check import SetupCheckInvalid, SetupCheckResult, parse_setup_check
from domain.setup_secret import SetupSecret, SetupSecretInvalid, parse_setup_secret
from domain.setup_template import MAX_TEMPLATE_BYTES
from infra.worker_dispatch import WorkerCallFailed, invoke_worker
from shared_utilities import error_response

logger = Logger(child=True)

# Stable error codes.
SETUP_NOT_SUPPORTED = "SETUP_NOT_SUPPORTED"
SETUP_UNAVAILABLE = "SETUP_UNAVAILABLE"
SETUP_CHECK_WORKER_ERROR = "SETUP_CHECK_WORKER_ERROR"
SETUP_CHECK_ANSWER_INVALID = "SETUP_CHECK_ANSWER_INVALID"


class SetupCheckRefused(Exception):
    """The check could not produce a result; ``response`` is what to answer."""

    def __init__(self, response):
        super().__init__("setup check refused")
        self.response = response


#: The worker's refusal of ``setup_secret`` while an earlier new key is under a minute old
#: (the endpoint caches a key for 60 seconds, design A.10). Passed on with its own status.
SETUP_KEY_BUSY = "SETUP_SECRET_BUSY"
#: The one action name the worker is asked: the contract with the control worker.
SETUP_KEY_ACTION = "setup_secret"
#: Refusals of ``setup_secret`` the worker may make that the platform passes on as they
#: are (status 409, a fixed message of its own). Any other refusal is the setup check's
#: ``SETUP_CHECK_WORKER_ERROR``.
_SETUP_SECRET_PASSED_ON = {
    SETUP_KEY_BUSY: "A key was made less than a minute ago. Wait a minute and try again.",
    SETUP_NOT_SUPPORTED: "This connector cannot make a setup key",
}


class SetupSecretRefused(Exception):
    """The new key could not be made; ``response`` is what to answer and ``outcome`` is a
    short word for the audit line."""

    def __init__(self, response, outcome: str):
        super().__init__("setup secret refused")
        self.response = response
        self.outcome = outcome


#: Where a type's package publishes its customer file, beside its ``handler.zip``:
#: ``connectors/<type>/<version>/<hash>/customer/template.json`` (the build project writes
#: it). The same prefix the API already reads artifacts from, so no further grant.
CUSTOMER_TEMPLATE_NAME = "customer/template.json"
ARTIFACTS_PREFIX = "connectors/"

_S3_CLIENT = None


def s3_client():
    """The S3 client for the artifacts bucket (created on first use)."""
    global _S3_CLIENT  # noqa: PLW0603 — one client per container
    if _S3_CLIENT is None:
        _S3_CLIENT = boto3.client("s3")
    return _S3_CLIENT


def customer_template_key(version_s3_key: str) -> str | None:
    """The published customer file's key for a catalog version whose worker is at ``version_s3_key``.

    ``None`` for a key that is not under the artifacts prefix or has no directory.
    """
    if not version_s3_key.startswith(ARTIFACTS_PREFIX) or "/" not in version_s3_key:
        return None
    directory = version_s3_key.rsplit("/", 1)[0]
    if ".." in directory.split("/"):
        return None
    return f"{directory}/{CUSTOMER_TEMPLATE_NAME}"


class TemplateNotPublished(Exception):
    """The version's package did not publish a customer file."""


class TemplateReadFailed(Exception):
    """The object store could not be read."""


def _is_missing(err: ClientError) -> bool:
    return str(err.response.get("Error", {}).get("Code", "")) in {"404", "NoSuchKey", "NotFound"}


def template_is_published(entry) -> bool:
    """Whether the catalog version published its customer file (one HEAD request).

    The cheapest place to know: the catalog entry already holds the artifact's address,
    and the file's key follows from it. A store error counts as "not published" and is
    logged: the view then shows no download rather than a link that fails.
    """
    key = customer_template_key(entry.s3_key)
    if key is None:
        return False
    try:
        head = s3_client().head_object(Bucket=entry.s3_bucket, Key=key)
    except ClientError as err:
        if not _is_missing(err):
            logger.warning(
                "Could not look for the published customer template",
                extra={"bucket": entry.s3_bucket, "key": key, "error": str(err)},
            )
        return False
    return int(head.get("ContentLength", 0)) <= MAX_TEMPLATE_BYTES


def read_published_template(entry) -> bytes:
    """The bytes of the catalog version's published customer file, at most the size cap.

    Raises :class:`TemplateNotPublished` or :class:`TemplateReadFailed`. A file above the
    cap is refused by :func:`domain.setup_template.parse_template` (the read stops one
    byte past it).
    """
    key = customer_template_key(entry.s3_key)
    if key is None:
        raise TemplateNotPublished(entry.s3_key)
    try:
        body = s3_client().get_object(Bucket=entry.s3_bucket, Key=key)["Body"]
        return body.read(MAX_TEMPLATE_BYTES + 1)
    except ClientError as err:
        if _is_missing(err):
            raise TemplateNotPublished(key) from err
        logger.error(
            "Could not read the published customer template",
            extra={"bucket": entry.s3_bucket, "key": key, "error": str(err)},
        )
        raise TemplateReadFailed(key) from err


def not_supported(item: dict):
    """409 for a connector whose type declares no ``setup``."""
    return error_response(
        409,
        SETUP_NOT_SUPPORTED,
        f"Connector type {item.get('connector_type')!r} has no setup",
    )


def run_setup_check(item: dict) -> SetupCheckResult:
    """Ask the connector's worker for ``check_setup`` and parse the answer.

    Raises :class:`SetupCheckRefused` carrying the 502 to answer when the worker could not
    be reached, refused, or answered in a shape the platform does not accept.
    """
    try:
        answer = invoke_worker(item, "check_setup")
    except WorkerCallFailed as err:
        logger.warning(
            "Setup check could not be run",
            extra={"connector_id": item.get("connector_id"), "worker_code": err.code},
        )
        raise SetupCheckRefused(
            error_response(
                502,
                SETUP_CHECK_WORKER_ERROR,
                "The connector's worker could not run the setup check",
                details=[{"field": "worker", "message": err.code}],
            )
        ) from err
    try:
        return parse_setup_check(answer)
    except SetupCheckInvalid as err:
        logger.error(
            "Setup check answer refused",
            extra={"connector_id": item.get("connector_id"), "reason": str(err)},
        )
        raise SetupCheckRefused(
            error_response(
                502,
                SETUP_CHECK_ANSWER_INVALID,
                "The connector's worker answered the setup check in a shape that is not accepted",
            )
        ) from err


def run_setup_secret(item: dict, name: str) -> SetupSecret:
    """Ask the connector's worker to make a NEW setup key called ``name``, and parse the answer.

    The API never reads or writes the key secret: the worker does, with the connector's own
    role. The worker's answer holds the key, so nothing here logs it, the worker's message,
    or the raw answer; the log lines name the connector, the action and a code only.

    Raises :class:`SetupSecretRefused` carrying the response to answer: the worker's own
    409 for a busy secret or an unsupported one, the setup check's 502 codes when the worker
    could not be reached, refused for another reason, or answered in a shape the platform
    does not accept.
    """
    try:
        answer = invoke_worker(item, SETUP_KEY_ACTION, {"name": name})
    except WorkerCallFailed as err:
        passed_on = _SETUP_SECRET_PASSED_ON.get(err.code) if err.status == 409 else None
        if passed_on is not None:
            raise SetupSecretRefused(
                error_response(409, err.code, passed_on), outcome=err.code.lower()
            ) from err
        logger.warning(
            "Setup secret could not be made",
            extra={"connector_id": item.get("connector_id"), "worker_code": err.code},
        )
        raise SetupSecretRefused(
            error_response(
                502,
                SETUP_CHECK_WORKER_ERROR,
                "The connector's worker could not make the setup key",
                details=[{"field": "worker", "message": err.code}],
            ),
            outcome="worker_error",
        ) from err
    try:
        return parse_setup_secret(answer, expected_name=name)
    except SetupSecretInvalid as err:
        # The reason names a rule, never the value; the answer itself is not logged.
        logger.error(
            "Setup secret answer refused",
            extra={"connector_id": item.get("connector_id"), "reason": str(err)},
        )
        raise SetupSecretRefused(
            error_response(
                502,
                SETUP_CHECK_ANSWER_INVALID,
                "The connector's worker answered in a shape that is not accepted",
            ),
            outcome="answer_invalid",
        ) from err
