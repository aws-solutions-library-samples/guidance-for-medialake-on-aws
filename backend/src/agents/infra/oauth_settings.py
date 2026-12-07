"""The OAuth landing route's URL.

UIStack owns the CloudFront domain, so it creates the agents workload identity
with ``https://{domain}/oauth/callback`` as its only return URL and writes that
URL to SSM. The agents stack deploys before UIStack and cannot read it at
deploy time, so the API reads it here at run time (once per container).
``AGENTS_OAUTH_RETURN_URL`` set directly wins (tests, local runs).
"""

from __future__ import annotations

import os
from functools import lru_cache


@lru_cache(maxsize=1)
def _from_parameter(name: str) -> str:
    import boto3

    return str(boto3.client("ssm").get_parameter(Name=name)["Parameter"]["Value"])


def return_url() -> str:
    explicit = os.environ.get("AGENTS_OAUTH_RETURN_URL", "")
    if explicit:
        return explicit
    name = os.environ.get("AGENTS_OAUTH_RETURN_URL_PARAM", "")
    return _from_parameter(name) if name else ""


def reset_cache() -> None:
    _from_parameter.cache_clear()
