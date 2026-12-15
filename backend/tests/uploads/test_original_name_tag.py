"""The uploader's file name travels with the object as ``medialake-original-name``.

The S3 key is a sanitized copy of the name, so without this tag an upload named
``Réunion (1).mov`` is registered as ``R_union_1_.mov`` and the original is lost.
"""

from __future__ import annotations

import base64
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

SRC = Path(__file__).resolve().parents[2] / "src" / "uploads"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from registration import (  # noqa: E402
    ORIGINAL_NAME_PREFIX,
    TAG_ORIGINAL_NAME,
    GenerationOrigin,
    build_origin_tags,
    encode_original_name,
)

#: S3 tag values: letters, digits, spaces and ``+ - = . _ : / @``, at most 256.
S3_TAG_VALUE = re.compile(r"^[\w\s+\-=.:/@]{1,256}$")


def _decode(value: str) -> str:
    assert value.startswith(ORIGINAL_NAME_PREFIX)
    return base64.b64decode(value[len(ORIGINAL_NAME_PREFIX) :]).decode("utf-8")


class TestEncode:
    def test_unicode_spaces_and_brackets_round_trip(self):
        name = "qa-ünïcødé 名前 (1).jpg"
        value = encode_original_name(name)
        assert value is not None
        assert S3_TAG_VALUE.match(value)
        assert _decode(value) == name

    def test_punctuation_s3_refuses_is_still_carried(self):
        name = "Tom & Jerry's #1 [final], 100%!.mov"
        value = encode_original_name(name)
        assert S3_TAG_VALUE.match(value)
        assert _decode(value) == name

    def test_blank_name_gives_no_tag(self):
        assert encode_original_name("") is None
        assert encode_original_name("   ") is None

    def test_long_name_fits_one_tag_and_keeps_its_extension(self):
        name = "é" * 300 + ".mp4"
        value = encode_original_name(name)
        assert len(value) <= 256
        assert S3_TAG_VALUE.match(value)
        decoded = _decode(value)
        assert decoded.endswith(".mp4")
        assert decoded.startswith("ééé")
        assert set(decoded[:-4]) == {"é"}  # cut at a character boundary, not mid-byte

    def test_long_name_without_extension_is_cut_cleanly(self):
        value = encode_original_name("名" * 200)
        decoded = _decode(value)
        assert len(value) <= 256
        assert set(decoded) == {"名"}


class TestOriginTags:
    def test_upload_carries_the_original_name(self):
        tags = build_origin_tags(
            upload_id="u-1", user_id="user-1", context="asset", original_name="Réunion (1).mov"
        )
        assert _decode(tags[TAG_ORIGINAL_NAME]) == "Réunion (1).mov"

    def test_no_name_means_no_tag(self):
        tags = build_origin_tags(upload_id="u-1", user_id="user-1", context="asset")
        assert TAG_ORIGINAL_NAME not in tags

    def test_generated_upload_with_a_name_stays_under_the_s3_tag_cap(self):
        tags = build_origin_tags(
            upload_id="u-1",
            user_id="user-1",
            context="asset",
            original_name="render.png",
            generation=GenerationOrigin(
                job_id="job-1",
                provider="p",
                model_id="m",
                source_asset_id="a-1",
                derivation="derivative",
            ),
        )
        assert len(tags) <= 10
        assert all(S3_TAG_VALUE.match(v) for v in tags.values())
