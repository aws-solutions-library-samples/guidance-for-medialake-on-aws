"""The Blob REST calls: names, XML, retries, the 401 refresh and the pinned reads."""

from __future__ import annotations

import base64

import azure_api
import pytest
from azure_api import AzureApi, encode_name, iso_time, md5_hex, parse_listing
from shared_utilities.copy_worker.errors import (
    ObjectGone,
    SignInLost,
    StoreError,
    StoreRefused,
    StoreUnavailable,
)

from tests.world import ACCOUNT, CONTAINER, FakeResponse

PAGE = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<EnumerationResults ServiceEndpoint="https://x/" ContainerName="c"><Blobs>'
    "<Blob><Name>a/b c.mov</Name><Properties>"
    "<Last-Modified>Sat, 19 Dec 2026 01:02:03 GMT</Last-Modified><Etag>0x8DC1</Etag>"
    "<Content-Length>12</Content-Length><Content-Type>video/mp4</Content-Type>"
    "<Content-MD5>XrY7u+Ae7tCTyyK7j1rNww==</Content-MD5><BlobType>BlockBlob</BlobType>"
    "</Properties></Blob></Blobs><NextMarker>m2</NextMarker></EnumerationResults>"
)


class FakeAuth:
    def __init__(self) -> None:
        self.invalidated = 0
        self.n = 0

    def token(self) -> str:
        self.n += 1
        return f"tok-{self.n}"

    def invalidate(self) -> None:
        self.invalidated += 1


class Script:
    """A session that answers the queued responses (or raises the queued exceptions) in order."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[dict] = []

    def request(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def api(*answers):
    session = Script(*answers)
    sleeps: list[float] = []
    auth = FakeAuth()
    return (
        AzureApi(auth, ACCOUNT, CONTAINER, session=session, sleep=sleeps.append),
        session,
        auth,
        sleeps,
    )


# ------------------------------------------------------------------------ small readers


@pytest.mark.parametrize(
    ("name", "encoded"),
    [
        ("a/b.mov", "a/b.mov"),
        ("a b/c#d?e%f+g.mov", "a%20b/c%23d%3Fe%25f%2Bg.mov"),
        ("ünï/ç.mov", "%C3%BCn%C3%AF/%C3%A7.mov"),
        ("/leading//double/", "/leading//double/"),
        ("a\\b", "a%5Cb"),
        ("x;y=z&w", "x%3By%3Dz%26w"),
    ],
)
def test_a_blob_name_is_percent_encoded_one_segment_at_a_time(name, encoded):
    assert encode_name(name) == encoded


def test_md5_is_base64_of_sixteen_bytes_as_thirty_two_hex_characters():
    assert md5_hex("XrY7u+Ae7tCTyyK7j1rNww==") == "5eb63bbbe01eeed093cb22bb8f5acdc3"
    for bad in (None, "", "not base64!!", base64.b64encode(b"short").decode()):
        assert md5_hex(bad) is None


def test_an_http_date_becomes_an_iso_utc_time():
    assert iso_time("Sat, 19 Dec 2026 01:02:03 GMT") == "2026-12-19T01:02:03.000Z"
    assert iso_time("Sat, 19 Dec 2026 03:02:03 +0200") == "2026-12-19T01:02:03.000Z"
    assert iso_time("nonsense") is None and iso_time(None) is None


# ------------------------------------------------------------------------ the listing's XML


def test_a_listing_page_is_read_with_its_marker():
    blobs, marker = parse_listing(PAGE.encode())
    assert marker == "m2" and len(blobs) == 1
    blob = blobs[0]
    assert (blob.name, blob.etag, blob.size, blob.blob_type) == (
        "a/b c.mov",
        "0x8DC1",
        12,
        "BlockBlob",
    )
    assert blob.checksum.encode() == "md5:5eb63bbbe01eeed093cb22bb8f5acdc3"
    assert blob.modified == "2026-12-19T01:02:03.000Z" and blob.version_id is None


def test_the_last_page_has_no_marker_and_a_blob_without_md5_has_no_checksum():
    page = PAGE.replace("<NextMarker>m2</NextMarker>", "<NextMarker />").replace(
        "<Content-MD5>XrY7u+Ae7tCTyyK7j1rNww==</Content-MD5>", "<Content-MD5 />"
    )
    blobs, marker = parse_listing(page.encode())
    assert marker is None and blobs[0].checksum is None


def test_an_encoded_name_is_percent_decoded_and_a_version_id_is_read():
    page = PAGE.replace(
        "<Name>a/b c.mov</Name>",
        '<Name Encoded="true">a%EF%BF%BE%20b.mov</Name><VersionId>V1</VersionId>',
    )
    blobs, _ = parse_listing(page.encode())
    assert blobs[0].name == "a\ufffe b.mov" and blobs[0].version_id == "V1"


def test_a_directory_and_other_blob_types_are_read_as_they_are():
    page = PAGE.replace(
        "<BlobType>BlockBlob</BlobType>",
        "<BlobType>PageBlob</BlobType><ResourceType>directory</ResourceType><AccessTier>Archive</AccessTier>",
    )
    blob = parse_listing(page.encode())[0][0]
    assert (blob.blob_type, blob.is_directory, blob.access_tier) == ("PageBlob", True, "Archive")


@pytest.mark.parametrize(
    "hostile",
    [
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa">]><EnumerationResults/>',
        b"<!doctype x><EnumerationResults/>",
        b'<!ENTITY a "b"><EnumerationResults/>',
        b'<?xml version="1.0"?><!DOCTYPE x SYSTEM "http://169.254.169.254/x"><EnumerationResults/>',
        b"<EnumerationResults><!NOTATION n SYSTEM 'x'></EnumerationResults>",
    ],
)
def test_a_page_with_a_doctype_or_an_entity_is_refused_before_it_is_parsed(hostile):
    with pytest.raises(StoreError) as caught:
        parse_listing(hostile)
    assert caught.value.code == "LISTING_UNSAFE"


def test_comments_and_cdata_are_allowed():
    page = PAGE.replace("<Blobs>", "<!-- ok --><Blobs>").replace(
        "<Content-Type>video/mp4</Content-Type>",
        "<Content-Type><![CDATA[video/mp4]]></Content-Type>",
    )
    assert parse_listing(page.encode())[0][0].content_type == "video/mp4"


@pytest.mark.parametrize(
    "bad",
    [
        b"<EnumerationResults><Blobs><Blob>",  # cut short
        b"",
        b"not xml at all",
        b"\xff\xfe<\x00E\x00>\x00",  # not UTF-8
        b"<EnumerationResults>\x00</EnumerationResults>",
        b"<Other/>",  # not a listing
        PAGE.replace("<Etag>0x8DC1</Etag>", "").encode(),
        PAGE.replace(
            "<Content-Length>12</Content-Length>", "<Content-Length>x</Content-Length>"
        ).encode(),
        PAGE.replace("<Name>a/b c.mov</Name>", "").encode(),
    ],
)
def test_a_page_that_is_not_a_well_formed_listing_is_refused_whole(bad):
    with pytest.raises(StoreError) as caught:
        parse_listing(bad)
    assert caught.value.code == "LISTING_MALFORMED"


def test_a_page_larger_than_the_bound_is_refused(monkeypatch):
    monkeypatch.setattr(azure_api, "MAX_LISTING_BYTES", 100)
    session = Script(FakeResponse(200, None, {}, PAGE.encode()))
    store_api = AzureApi(FakeAuth(), ACCOUNT, CONTAINER, session=session)
    with pytest.raises(StoreError) as caught:
        store_api.list_page(None)
    assert caught.value.code == "LISTING_TOO_LARGE"


def test_a_page_is_read_in_pieces_and_the_response_is_closed():
    response = FakeResponse(200, None, {}, PAGE.encode())
    a, _, _, _ = api(response)
    blobs, marker = a.list_page("m1")
    assert marker == "m2" and len(blobs) == 1 and response.closed


# ------------------------------------------------------------------------ what a call says


def test_every_call_is_pinned_to_the_service_version_and_carries_the_token():
    a, session, auth, _ = api(FakeResponse(200, None, {}, PAGE.encode()))
    a.list_page("m1", page_size=5)
    call = session.calls[0]
    assert call["headers"]["x-ms-version"] == azure_api.X_MS_VERSION == "2024-11-04"
    assert call["headers"]["Authorization"] == "Bearer tok-1"
    assert call["params"] == {
        "restype": "container",
        "comp": "list",
        "maxresults": 5,
        "marker": "m1",
    }
    assert call["url"] == f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}"


def test_a_range_read_is_inclusive_and_pinned_by_etag_with_if_match():
    a, session, _, _ = api(FakeResponse(206, None, {}, b"abc"))
    a.read("dir/a b.mov", ("etag", "0x8DC1"), 10, 20)
    call = session.calls[0]
    assert call["headers"]["x-ms-range"] == "bytes=10-19"
    assert call["headers"]["If-Match"] == '"0x8DC1"' and call["params"] is None
    assert call["url"].endswith("/dir/a%20b.mov")


def test_a_range_read_of_a_version_id_names_the_version_and_sends_no_if_match():
    a, session, _, _ = api(FakeResponse(206, None, {}, b"abc"))
    a.read("a.mov", ("versionid", "2026-12-19T01:02:03.0000001Z"), 0, 3)
    call = session.calls[0]
    assert call["params"] == {"versionid": "2026-12-19T01:02:03.0000001Z"}
    assert "If-Match" not in call["headers"]


@pytest.mark.parametrize("status", [404, 412])
def test_a_missing_or_changed_version_is_object_gone(status):
    a, _, _, _ = api(FakeResponse(status, None, {"x-ms-error-code": "ConditionNotMet"}))
    with pytest.raises(ObjectGone) as caught:
        a.read("a.mov", ("etag", "x"), 0, 1)
    assert caught.value.status == status


def test_properties_are_read_from_the_headers_and_a_404_is_none():
    headers = {
        "ETag": '"0x8DC1"',
        "Content-Length": "12",
        "Content-MD5": "XrY7u+Ae7tCTyyK7j1rNww==",
        "x-ms-blob-type": "BlockBlob",
        "x-ms-version-id": "V9",
        "x-ms-access-tier": "Cool",
        "Last-Modified": "Sat, 19 Dec 2026 01:02:03 GMT",
        "Content-Type": "video/mp4",
    }
    a, session, _, _ = api(FakeResponse(200, None, headers), FakeResponse(404))
    blob = a.get_properties("a.mov")
    assert session.calls[0]["method"] == "HEAD"
    assert (blob.etag, blob.size, blob.version_id, blob.access_tier) == ("0x8DC1", 12, "V9", "Cool")
    assert blob.checksum.value == "5eb63bbbe01eeed093cb22bb8f5acdc3"
    assert a.get_properties("gone.mov") is None


def test_properties_that_lack_an_etag_are_refused():
    a, _, _, _ = api(FakeResponse(200, None, {"Content-Length": "1"}))
    with pytest.raises(StoreError):
        a.get_properties("a.mov")


# ------------------------------------------------------------------------ retries


def test_429_honours_retry_after_then_succeeds():
    a, session, _, sleeps = api(
        FakeResponse(429, None, {"Retry-After": "7"}), FakeResponse(200, None, {}, PAGE.encode())
    )
    a.list_page(None)
    assert len(session.calls) == 2 and 7 <= sleeps[0] <= 10.5


def test_retry_after_is_capped():
    a, _, _, sleeps = api(
        FakeResponse(503, None, {"Retry-After": "9999"}), FakeResponse(200, None, {}, PAGE.encode())
    )
    a.list_page(None)
    assert sleeps[0] <= azure_api.MAX_RETRY_AFTER_SECONDS * 1.5


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_errors_are_retried(status):
    a, session, _, _ = api(FakeResponse(status), FakeResponse(200, None, {}, PAGE.encode()))
    a.list_page(None)
    assert len(session.calls) == 2


def test_a_store_that_keeps_failing_is_unavailable_after_the_retries():
    answers = [FakeResponse(503) for _ in range(len(azure_api.RETRY_DELAYS) + 1)]
    a, session, _, sleeps = api(*answers)
    with pytest.raises(StoreUnavailable) as caught:
        a.list_page(None)
    assert caught.value.code == "HTTP_503" and len(session.calls) == len(answers)
    assert len(sleeps) == len(azure_api.RETRY_DELAYS)


def test_a_network_error_is_retried_then_unavailable():
    answers = [ConnectionError("boom") for _ in range(len(azure_api.RETRY_DELAYS) + 1)]
    a, _, _, _ = api(*answers)
    with pytest.raises(StoreUnavailable) as caught:
        a.get_properties("a.mov")
    assert caught.value.code == "ConnectionError" and "boom" not in str(caught.value)


# ------------------------------------------------------------------------ 401 and 403


def test_a_401_replaces_the_token_and_tries_once_more():
    a, session, auth, _ = api(FakeResponse(401), FakeResponse(200, None, {}, PAGE.encode()))
    a.list_page(None)
    assert auth.invalidated == 1
    assert [c["headers"]["Authorization"] for c in session.calls] == [
        "Bearer tok-1",
        "Bearer tok-2",
    ]


def test_a_second_401_is_a_lost_sign_in():
    a, _, auth, _ = api(FakeResponse(401), FakeResponse(401))
    with pytest.raises(SignInLost):
        a.list_page(None)
    assert auth.invalidated == 1


def test_a_403_is_refused_with_azures_own_code_and_no_body():
    a, _, _, _ = api(
        FakeResponse(403, None, {"x-ms-error-code": "AuthorizationPermissionMismatch"})
    )
    with pytest.raises(StoreRefused) as caught:
        a.list_page(None)
    assert caught.value.code == "AuthorizationPermissionMismatch" and caught.value.status == 403


def test_a_missing_container_is_container_not_found():
    a, _, _, _ = api(FakeResponse(404, None, {"x-ms-error-code": "ContainerNotFound"}))
    with pytest.raises(StoreRefused) as caught:
        a.list_page(None)
    assert caught.value.code == "CONTAINER_NOT_FOUND"
