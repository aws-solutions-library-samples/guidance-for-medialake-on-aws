"""Uploads domain events (published to the shared EventBridge bus).

``UploadRegistered`` is the completion signal for the async intake path: emitted
by the asset-registered correlation worker once an uploaded object's Asset
exists (either registrant — the core for managed uploads, the connector worker
for connector-targeted ones). Notifications consumes it to deliver the
"your upload is ready" push with a link to the resource; the upload tray reads
the same fact from the session row (``assetId`` + status ``registered``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

_SOURCE = "media-lake.uploads"


@dataclass
class UploadRegistered:
    """An uploaded object became a library asset (session → asset correlated)."""

    upload_id: str = ""
    tenant_id: str = ""
    user_id: str = ""
    asset_id: str = ""
    file_name: str = ""
    context: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="UploadRegistered", init=False)
