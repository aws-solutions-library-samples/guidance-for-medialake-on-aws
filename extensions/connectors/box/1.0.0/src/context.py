"""What one invocation works with: the rows, the Box client, the settings, the copy queue."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from box_api import BoxClient
from config import Settings
from state import Rows


@dataclass
class Ctx:
    rows: Rows
    client: BoxClient
    settings: Settings
    #: ``send_copy(message, delay_seconds)``: put one copy on the copy function's queue.
    send_copy: Callable[[dict[str, Any], int], None]
    connector_id: str = ""
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    #: ``{folderId: SOURCE# row}`` read when the invocation began.
    watched: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Folder ids already noted as holding files this invocation (see ``files.note_folders``).
    seen_folders: set[str] = field(default_factory=set)
