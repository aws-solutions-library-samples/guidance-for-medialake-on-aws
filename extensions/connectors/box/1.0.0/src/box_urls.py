"""Box link and item helpers."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from box_errors import InvalidBoxLink

ROOT_FOLDER_ID = "0"

_ID = re.compile(r"[0-9]{1,30}")
# https://app.box.com/folder/123, https://<enterprise>.app.box.com/folder/123,
# https://<enterprise>.box.com/folder/123, optionally /folders/123 or /file/.. paths.
_FOLDER_PATH = re.compile(r"^/(?:folder|folders)/([0-9]+)/?$")
_BOX_HOST = re.compile(r"^(?:[a-z0-9-]+\.)*box\.com$")


def parse_folder_link(text: str) -> str:
    """Folder id from a pasted Box folder link, or from a bare numeric id.

    The root folder (id ``0``, "All Files") is accepted: a root watch is allowed.
    Raises ``InvalidBoxLink`` for anything else. Shared-link forms (``/s/<hash>``) carry
    no folder id and are refused with their own message.
    """
    raw = (text or "").strip()
    if not raw:
        raise InvalidBoxLink("Enter a Box folder link.")
    if _ID.fullmatch(raw):
        folder_id = raw
    else:
        parts = urlsplit(raw if "//" in raw else f"https://{raw}")
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("https", "http") or not _BOX_HOST.match(host):
            raise InvalidBoxLink("That is not a Box link.")
        if parts.username or parts.password:
            raise InvalidBoxLink("That is not a Box link.")
        match = _FOLDER_PATH.match(parts.path)
        if not match:
            if parts.path.startswith(("/s/", "/v/")):
                raise InvalidBoxLink(
                    "Shared links are not supported. Open the folder in Box and copy its address."
                )
            raise InvalidBoxLink("That Box link is not a folder link.")
        folder_id = match.group(1)
    return folder_id.lstrip("0") or ROOT_FOLDER_ID


def is_web_link(item: dict) -> bool:
    """True for a Box web link entry, which the caller reports as skipped (R3.39)."""
    return item.get("type") == "web_link"


def is_folder(item: dict) -> bool:
    return item.get("type") == "folder"


def is_file(item: dict) -> bool:
    return item.get("type") == "file"
