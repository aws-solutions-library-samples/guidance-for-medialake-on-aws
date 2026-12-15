"""Reading the uploader's file name off a landed object's tags.

Verified live on a deployed environment: a browser upload named
``qa-ünïcødé 名前 (1).jpg`` registered as ``qa-_n_c_d_1_.jpg``, because intake titles
the asset from the sanitized key. The uploads service now signs the real name in as
``medialake-original-name``; this reads it back.
"""

from __future__ import annotations

import base64

from domain.upload_origin import TAG_ORIGINAL_NAME, original_name_from_object_tags


def _tag(name: str) -> dict[str, str]:
    return {TAG_ORIGINAL_NAME: "b64:" + base64.b64encode(name.encode("utf-8")).decode("ascii")}


class TestReadsTheName:
    def test_unicode_spaces_and_brackets(self):
        assert (
            original_name_from_object_tags(_tag("qa-ünïcødé 名前 (1).jpg"))
            == "qa-ünïcødé 名前 (1).jpg"
        )

    def test_alongside_the_other_upload_tags(self):
        tags = {"medialake-uploaded-by": "user-1", "medialake-context": "asset", **_tag("a b.png")}
        assert original_name_from_object_tags(tags) == "a b.png"


class TestFallsBackToTheKey:
    def test_no_tags(self):
        assert original_name_from_object_tags(None) is None
        assert original_name_from_object_tags({}) is None

    def test_tag_without_the_marker(self):
        assert original_name_from_object_tags({TAG_ORIGINAL_NAME: "plain.jpg"}) is None

    def test_tag_that_is_not_base64(self):
        assert original_name_from_object_tags({TAG_ORIGINAL_NAME: "b64:not base64!"}) is None

    def test_tag_that_is_not_utf8(self):
        value = "b64:" + base64.b64encode(b"\xff\xfe\xfd").decode("ascii")
        assert original_name_from_object_tags({TAG_ORIGINAL_NAME: value}) is None

    def test_blank_name(self):
        assert original_name_from_object_tags(_tag("   ")) is None


class TestIsDisplayTextOnly:
    def test_a_path_keeps_only_its_last_segment(self):
        assert original_name_from_object_tags(_tag("../../other/evil.png")) == "evil.png"
        assert original_name_from_object_tags(_tag("C:\\Users\\me\\clip.mov")) == "clip.mov"

    def test_control_characters_are_dropped(self):
        assert original_name_from_object_tags(_tag("cl\x00ip\n.mov")) == "clip.mov"

    def test_length_is_capped(self):
        assert len(original_name_from_object_tags(_tag("x" * 400))) == 255
