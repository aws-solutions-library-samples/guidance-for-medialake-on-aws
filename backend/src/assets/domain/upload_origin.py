"""Reading the uploader's original file name back off a landed object's tags.

A browser upload lands under a sanitized key (ASCII letters, digits, ``_ . -``), so
the key alone turns ``Réunion (1).mov`` into ``R_union_1_.mov``. The uploads
service signs the name the uploader chose into the object as
``medialake-original-name``; the connector registers the object and passes its tags
through, and this module turns that tag back into a title.

The encoding mirrors ``uploads/registration.py`` exactly: ``b64:`` followed by the
base64 of the UTF-8 name. Divergence here is silent — a renamed key or a changed
prefix does not fail, it just titles assets from the key again.

Pure functions only — no AWS imports.
"""

from __future__ import annotations

import base64
import binascii
import re

TAG_ORIGINAL_NAME = "medialake-original-name"
ORIGINAL_NAME_PREFIX = "b64:"

#: A title is display text, never a path: control characters are dropped and
#: anything up to the last slash is ignored.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MAX_TITLE = 255


def original_name_from_object_tags(object_tags: dict[str, str] | None) -> str | None:
    """The uploader's file name, or None when the tag is absent or unreadable."""
    if not object_tags:
        return None
    value = object_tags.get(TAG_ORIGINAL_NAME)
    if not isinstance(value, str) or not value.startswith(ORIGINAL_NAME_PREFIX):
        return None
    try:
        name = base64.b64decode(value[len(ORIGINAL_NAME_PREFIX) :], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    name = _CONTROL.sub("", name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name[:_MAX_TITLE] or None
