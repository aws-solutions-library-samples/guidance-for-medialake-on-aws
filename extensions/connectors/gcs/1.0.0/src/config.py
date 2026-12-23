"""The Google Cloud Storage connector's settings, read from ``CONNECTOR_CONFIG``.

The connectors service validates the settings against this version's template and puts them
in the worker's environment as ``CONNECTOR_CONFIG`` (JSON keyed by the declared names), at
provisioning and again whenever they change. The shared settings (patterns, delete choice,
schedule, copy runs) are read by :func:`shared_utilities.copy_worker.settings.common_settings`;
this module adds the three that are Google's own.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from shared_utilities.copy_worker.settings import (
    ConfigError,
    Settings,
    common_settings,
    parse_json,
    text,
)

_PROJECT_ID = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_PROJECT_NUMBER = re.compile(r"^[0-9]{6,20}$")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$")

#: The pool, provider and push names the customer's template makes (design A.8).
SHORT_ID_LENGTH = 8


@dataclass(frozen=True)
class GcsConfig:
    settings: Settings
    project_id: str
    project_number: str


def load(raw_json: str | None) -> GcsConfig:
    """Parse ``CONNECTOR_CONFIG``; raise :class:`ConfigError` when it is absent or unusable."""
    return config_from(parse_json(raw_json))


def load_settings(raw_json: str | None) -> Settings:
    return load(raw_json).settings


def config_from(raw: Mapping[str, Any]) -> GcsConfig:
    project_id = text(raw, "projectId")
    project_number = text(raw, "projectNumber")
    bucket = text(raw, "sourceBucket")
    if not _PROJECT_ID.match(project_id):
        raise ConfigError("projectId is not a Google project id")
    if not _PROJECT_NUMBER.match(project_number):
        raise ConfigError("projectNumber must be 6 to 20 digits")
    if not _BUCKET.match(bucket):
        raise ConfigError("sourceBucket is not a bucket name")
    return GcsConfig(
        settings=common_settings(raw, source=bucket),
        project_id=project_id,
        project_number=project_number,
    )


def short_id(connector_id: str) -> str:
    """The connector's short id: the first 8 characters of its id (a UUID, so lowercase hex).
    The customer's template names the pool and the topic from it."""
    return connector_id[:SHORT_ID_LENGTH]
