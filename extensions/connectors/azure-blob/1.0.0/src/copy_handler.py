"""Azure Blob Storage connector 1.0.0: the copy function.

One blob per queue message (``{"fileId", "name", "versionId", "key", "kind", "attempt",
"syncId"?, "retryKey"?}``). The shared copy engine reads the blob's pinned version by range and
writes it, in slices across runs, to ``key`` (the blob's name) in the connector's landing
bucket. The size is always checked; the whole blob's MD5 is checked against Azure's when Azure
has one (under 5 GiB, or with ``deepVerify``); a blob with no MD5 is checked by size, with every
read pinned to the version (:mod:`shared_utilities.copy_worker.copy_run`).
"""

from __future__ import annotations

import os
from typing import Any

import azure_store
import config as cfg
from shared_utilities.copy_worker.copy_run import handle_queue_event

SOURCE_SYSTEM = "azure-blob"


def handler(event: Any, context: Any) -> dict[str, Any]:
    return handle_queue_event(
        event,
        context,
        settings=cfg.load_settings(os.environ.get("CONNECTOR_CONFIG")),
        make_store=azure_store.make_store,
        source_system=SOURCE_SYSTEM,
    )
