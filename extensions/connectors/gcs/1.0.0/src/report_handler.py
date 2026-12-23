"""Google Cloud Storage connector 1.0.0: the report function.

One object per queue message (``{"fileId", "attempt"}``). The copy function sends the first
one 15 seconds after a copy lands. The function finds the asset by the copy's key under the
connector's own root and reports the object's name, path, modified time and Original
location to it (:mod:`shared_utilities.copy_worker.report_run`).
"""

from __future__ import annotations

import os
from typing import Any

import config as cfg
import gcs_store
from shared_utilities.copy_worker.report_run import handle_queue_event


def handler(event: Any, context: Any) -> dict[str, Any]:
    return handle_queue_event(
        event,
        settings=cfg.load_settings(os.environ.get("CONNECTOR_CONFIG")),
        make_store=gcs_store.make_store,
    )
