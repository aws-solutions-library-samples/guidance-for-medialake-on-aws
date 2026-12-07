"""Assume a runtime-model location's role for one operation.

The model-specific AssumeRole helper: the satellite's ``_get_credentials``
copies assume the satellite's provisioning role and take no session tags or source identity, so
model operations use this instead, and no satellite caller changes.
"""

from __future__ import annotations

from typing import Any

import boto3

from ..state.location_trust import LocationSessionRequest

__all__ = ["assume_location_session"]


def assume_location_session(request: LocationSessionRequest, *, sts: Any = None) -> dict[str, str]:
    """Credentials for ``request`` as boto3 client keyword arguments.

    The external ID, session tags, source identity and session policy go to STS exactly as built
    by :func:`~..state.location_trust.session_request`; nothing is logged here.
    """
    client = sts or boto3.client("sts")
    creds = client.assume_role(**request.as_kwargs())["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }
