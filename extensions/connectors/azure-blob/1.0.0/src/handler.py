"""Azure Blob Storage connector 1.0.0: the control worker.

Copies the blobs of one container into the connector's own landing bucket (the platform's
ingest function registers each copy as an asset) and keeps the copy in step with Azure.
Nothing is ever written to Azure. All of the logic is the shared copying worker's
(:mod:`shared_utilities.copy_worker.worker`); this module hands it the three things that are
Azure's own: the settings (:mod:`config`), the container (:mod:`azure_store`) and how an Event
Grid notice becomes a hint (:mod:`hooks`).

The platform invokes this worker with ``{"action": ...}``: ``tick``, ``sync`` (``mode``
``count`` or ``copy``), ``sync_retry``, ``list``, ``check_setup``, ``setup_secret`` (a new key
for the connector's key secret, answered once and never logged), ``cleanup``, ``stats``,
``webhook_pause``, ``webhook_resume`` and ``asset_update_retry``. In notify mode the connector's
hooks queue feeds this function too: each message is a hint to look at one blob.
"""

from __future__ import annotations

import logging
from typing import Any

import azure_store
import config as cfg
import hooks
from shared_utilities.copy_worker.worker import ACTIONS, ControlLambda

try:  # Lambda Powertools is a layer; tests may not have it on the path.
    from aws_lambda_powertools import Logger

    logger = Logger(service="azure-blob-connector")
except ImportError:  # pragma: no cover
    logger = logging.getLogger(__name__)

_CONTROL = ControlLambda(
    load_settings=cfg.load_settings,
    make_store=azure_store.make_store,
    parse_hint=hooks.parse_hint,
)


def handler(event: Any, context: Any) -> dict[str, Any]:
    return _CONTROL(event, context)


__all__ = ["ACTIONS", "handler"]
