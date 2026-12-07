"""Client for the CF Template Generator worker Lambda.

The region-onboarding routes delegate **all** cross-account CloudFormation
template generation to the single canonical generator worker
(``config/workers/cf_template_generator``) so there is exactly one place that
builds the template. This module centralizes the synchronous invoke and
response parsing; routes never build templates inline.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)


class CfTemplateGeneratorError(Exception):
    """Raised when the CF template generator cannot produce a template.

    Covers a missing generator ARN (misconfiguration), a failed invoke, and a
    non-success response from the worker.
    """


def invoke_cf_template_generator(payload: dict[str, Any]) -> dict[str, Any]:
    """Invoke the CF Template Generator worker synchronously and return its result.

    Args:
        payload: Event payload for the worker — ``target_account_id``,
            ``regions``, ``enabled_services``, ``display_name``, ``tenant_id``,
            ``registration_id`` and ``external_id``.

    Returns:
        The worker's success result dict (``status == "success"``) containing
        ``template``, ``template_url``, ``console_url``, ``expires_at`` and
        ``external_id``.

    Raises:
        CfTemplateGeneratorError: If the generator ARN is not configured, the
            invoke fails, or the worker returns a non-success status.
    """
    generator_arn = os.environ.get("CF_TEMPLATE_GENERATOR_ARN", "")
    if not generator_arn:
        raise CfTemplateGeneratorError("CF_TEMPLATE_GENERATOR_ARN is not configured")

    client = boto3.client("lambda")
    try:
        response = client.invoke(
            FunctionName=generator_arn,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload),
        )
        result: dict[str, Any] = json.loads(response["Payload"].read())
    except Exception as exc:  # noqa: BLE001 — surface any invoke/parse failure uniformly
        raise CfTemplateGeneratorError(f"Failed to invoke CF Template Generator: {exc}") from exc

    if result.get("status") != "success":
        logger.error("CF Template Generator returned failure", extra={"response": result})
        raise CfTemplateGeneratorError(
            f"CF Template Generator returned a non-success status: {result.get('status')!r}"
        )

    return result
