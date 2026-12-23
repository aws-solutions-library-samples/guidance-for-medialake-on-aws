"""Google Cloud Storage connector 1.0.0: the control worker.

Copies the objects of one Cloud Storage bucket into the connector's own landing bucket (the
platform's ingest function registers each copy as an asset) and keeps the copy in step with
Google. Nothing is ever written to Google. All of the logic is the shared copying worker's
(:mod:`shared_utilities.copy_worker.worker`); this module hands it the three things that are
Google's own: the settings (:mod:`config`), the bucket (:mod:`gcs_store`) and how a Pub/Sub
notice becomes a hint (:mod:`hooks`).

The platform invokes this worker with ``{"action": ...}``: ``tick``, ``sync`` (``mode``
``count`` or ``copy``), ``sync_retry``, ``list``, ``check_setup``, ``cleanup``, ``stats``,
``webhook_pause``, ``webhook_resume`` and ``asset_update_retry``. In notify mode the connector's
hooks queue feeds this function too: each message is a hint to look at one object.
"""

from __future__ import annotations

import logging
from typing import Any

import config as cfg
import gcs_store
import hooks
from shared_utilities.copy_worker.worker import ACTIONS, ControlLambda

try:  # Lambda Powertools is a layer; tests may not have it on the path.
    from aws_lambda_powertools import Logger

    logger = Logger(service="gcs-connector")
except ImportError:  # pragma: no cover
    logger = logging.getLogger(__name__)

_CONTROL = ControlLambda(
    load_settings=cfg.load_settings,
    make_store=gcs_store.make_store,
    parse_hint=hooks.parse_hint,
)


def handler(event: Any, context: Any) -> dict[str, Any]:
    return _CONTROL(event, context)


__all__ = ["ACTIONS", "handler"]
