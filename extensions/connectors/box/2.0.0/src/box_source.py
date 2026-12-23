"""``BoxByteSource``: the copy engine's ByteSource backed by the Box client.

The ByteSource interface lives in the shared layer
(``shared_utilities.remote_copy.source``) and is imported from there.
"""

from __future__ import annotations

from collections.abc import Iterator

from box_api import BoxClient
from box_errors import BoxBadRequest, BoxNotFound
from shared_utilities.remote_copy.source import Checksum, SourceChanged, SourceObject


class BoxByteSource:
    def __init__(self, client: BoxClient, *, chunk_size: int = 1024 * 1024) -> None:
        self._client = client
        self._chunk = chunk_size

    def describe(self, ref: str) -> SourceObject:
        """Current version of the file. A trashed or deleted file raises BoxNotFound."""
        meta = self._client.get_file(ref)
        if meta.get("type") != "file":
            raise BoxBadRequest("Box item is not a file.")
        if meta.get("item_status") not in (None, "active"):
            raise BoxNotFound("Box file is not active.", status=404)
        version = (meta.get("file_version") or {}).get("id")
        if not version:
            raise BoxBadRequest("Box file has no version id.")
        sha1 = meta.get("sha1")
        return SourceObject(
            ref=str(meta["id"]),
            version_id=str(version),
            size=int(meta["size"]),
            name=str(meta["name"]),
            checksum=Checksum("sha1", sha1.lower()) if sha1 else None,
        )

    def read_range(self, obj: SourceObject, start: int, end: int) -> Iterator[bytes]:
        """Bytes [start, end) of exactly ``obj.version_id``.

        The download is pinned with ``?version=``. If Box can no longer serve that
        version (404 and the file now reports another version), raises SourceChanged.
        """
        if start < 0 or end < start or end > obj.size:
            raise ValueError("range outside the object")
        if start == end:
            return iter(())
        return self._stream(obj, start, end)

    def _stream(self, obj: SourceObject, start: int, end: int) -> Iterator[bytes]:
        try:
            resp = self._client.download(
                obj.ref, version_id=obj.version_id, byte_range=(start, end - 1)
            )
        except BoxNotFound:
            self._raise_if_changed(obj)
            raise
        remaining = end - start
        try:
            if resp.status_code == 200 and start != 0:
                raise BoxBadRequest("Box ignored the Range header.", status=200)
            for chunk in resp.iter_content(chunk_size=self._chunk):
                if not chunk:
                    continue
                chunk = chunk[:remaining]
                remaining -= len(chunk)
                yield chunk
                if remaining == 0:
                    break
        finally:
            resp.close()
        if remaining:
            raise BoxBadRequest("Box ended the download early.")

    def _raise_if_changed(self, obj: SourceObject) -> None:
        current = self.describe(obj.ref)  # raises BoxNotFound itself if the file is gone
        if current.version_id != obj.version_id:
            raise SourceChanged(f"{obj.ref} is now version {current.version_id}")
