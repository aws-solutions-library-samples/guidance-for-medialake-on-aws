"""The origin(s) of this deployment's web app, which the OAuth redirect URI must be on.

The CDK construct passes the SSM parameter that holds the CloudFront domain
(``WEB_APP_ORIGIN_SSM_PARAM``); the domain is read once and kept. Anything that
cannot be resolved yields no origin, so every redirect is refused (fail closed).
``OAUTH_ALLOW_LOCALHOST_REDIRECT=true`` is the explicit development flag.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)


class WebAppOrigins:
    def __init__(self, param_name: str | None = None, ssm_client: Any | None = None) -> None:
        self._param = (
            os.environ.get("WEB_APP_ORIGIN_SSM_PARAM", "") if param_name is None else param_name
        )
        self._ssm = ssm_client
        self._cached: frozenset[str] | None = None
        self.allow_localhost = (
            os.environ.get("OAUTH_ALLOW_LOCALHOST_REDIRECT", "").lower() == "true"
        )

    def origins(self) -> frozenset[str]:
        if self._cached is not None:
            return self._cached
        if not self._param:
            return frozenset()
        try:
            client = self._ssm or boto3.client("ssm")
            domain = client.get_parameter(Name=self._param)["Parameter"]["Value"].strip()
        except Exception:  # noqa: BLE001 - fail closed; retried on the next request
            logger.exception("Could not read the web app domain")
            return frozenset()
        if not domain:
            return frozenset()
        host = domain.removeprefix("https://").rstrip("/")
        self._cached = frozenset({f"https://{host.lower()}"})
        return self._cached
