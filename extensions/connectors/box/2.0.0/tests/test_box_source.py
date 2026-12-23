from __future__ import annotations

import pytest
from box_errors import BoxBadRequest, BoxNotFound
from box_source import BoxByteSource
from shared_utilities.remote_copy.source import Checksum, SourceChanged, SourceObject

from tests.fakes import FakeResponse as R

DL = "https://dl.boxcloud.com/d/1/abc/download"


def _file(version="v1", **kw):
    meta = {
        "type": "file",
        "id": "9",
        "name": "clip.mov",
        "size": 10,
        "sha1": "ABCDEF",
        "file_version": {"id": version},
        "item_status": "active",
    }
    meta.update(kw)
    return meta


def test_describe_maps_fields(make_client):
    client, _ = make_client(R(200, _file()))
    obj = BoxByteSource(client).describe("9")
    assert obj == SourceObject(
        ref="9", version_id="v1", size=10, name="clip.mov", checksum=Checksum("sha1", "abcdef")
    )


def test_describe_trashed_is_not_found(make_client):
    client, _ = make_client(R(200, _file(item_status="trashed")))
    with pytest.raises(BoxNotFound):
        BoxByteSource(client).describe("9")


def test_describe_rejects_folder(make_client):
    client, _ = make_client(R(200, _file(type="folder")))
    with pytest.raises(BoxBadRequest):
        BoxByteSource(client).describe("9")


def test_read_range_is_half_open_and_pinned(make_client):
    client, s = make_client(R(302, None, {"Location": DL}), R(206, None, {}, [b"234", b"56"]))
    obj = SourceObject("9", "v1", 10, "clip.mov")
    data = b"".join(BoxByteSource(client).read_range(obj, 2, 7))
    assert data == b"23456"
    assert s.calls[0]["headers"]["Range"] == "bytes=2-6"
    assert s.calls[0]["params"] == {"version": "v1"}


def test_read_range_empty_makes_no_call(make_client):
    client, s = make_client()
    obj = SourceObject("9", "v1", 10, "n")
    assert list(BoxByteSource(client).read_range(obj, 4, 4)) == []
    assert s.calls == []


def test_read_range_out_of_bounds(make_client):
    client, _ = make_client()
    with pytest.raises(ValueError):
        BoxByteSource(client).read_range(SourceObject("9", "v1", 10, "n"), 0, 11)


def test_version_gone_and_file_has_new_version_raises_source_changed(make_client):
    client, _ = make_client(R(404, {"code": "not_found"}), R(200, _file(version="v2")))
    obj = SourceObject("9", "v1", 10, "n")
    with pytest.raises(SourceChanged):
        list(BoxByteSource(client).read_range(obj, 0, 5))


def test_404_with_same_version_stays_not_found(make_client):
    client, _ = make_client(R(404), R(200, _file(version="v1")))
    with pytest.raises(BoxNotFound):
        list(BoxByteSource(client).read_range(SourceObject("9", "v1", 10, "n"), 0, 5))


def test_ignored_range_is_an_error(make_client):
    client, _ = make_client(R(302, None, {"Location": DL}), R(200, None, {}, [b"0123456789"]))
    with pytest.raises(BoxBadRequest):
        list(BoxByteSource(client).read_range(SourceObject("9", "v1", 10, "n"), 2, 5))


def test_short_body_is_an_error(make_client):
    client, _ = make_client(R(302, None, {"Location": DL}), R(206, None, {}, [b"23"]))
    with pytest.raises(BoxBadRequest):
        list(BoxByteSource(client).read_range(SourceObject("9", "v1", 10, "n"), 2, 5))
