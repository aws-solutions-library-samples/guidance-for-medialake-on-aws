"""The JSON API client and the store over it: facts, paging, names, ranges, retries."""

from __future__ import annotations

import logging

import gcs_api
import pytest
from gcs_auth import GcsAuth
from gcs_store import GcsStore
from shared_utilities.copy_worker.errors import (
    ObjectGone,
    SignInLost,
    StoreRefused,
    StoreUnavailable,
)
from shared_utilities.remote_copy.source import SourceChanged

from tests.world import AUDIENCE, BUCKET, PROJECT_NUMBER, SHORT_ID, FakeGoogle, crc32c_b64


class Creds:
    def __call__(self):
        from botocore.credentials import Credentials

        return Credentials(
            "AKIAEXAMPLE", "secret-key-material", "session-token"
        ).get_frozen_credentials()


def make(google=None):
    google = google or FakeGoogle()
    slept: list[float] = []
    auth = GcsAuth(
        project_number=PROJECT_NUMBER,
        short_id=SHORT_ID,
        session=google,
        credentials=Creds(),
        region="us-east-1",
        sleep=slept.append,
    )
    api = gcs_api.GcsApi(auth, BUCKET, session=google, sleep=slept.append)
    return api, google, GcsStore(api, auth), slept


# ------------------------------------------------------------------ checksums


def test_crc32c_is_base64_big_endian_as_eight_hex_characters():
    # The CRC32C of "123456789" is 0xE3069283 (the standard check value).
    assert gcs_api.crc32c_hex("4waSgw==") == "e3069283"
    assert crc32c_b64(b"123456789") == "4waSgw=="
    assert gcs_api.crc32c_hex(None) is None
    assert gcs_api.crc32c_hex("not base64 !!") is None
    assert gcs_api.crc32c_hex("AAAA") is None  # three bytes: not a CRC32C


def test_facts_carry_generation_size_checksum_time_and_type():
    api, google, *_ = make()
    generation = google.put("raw/a.mov", b"123456789", "video/quicktime")
    facts = api.get_object("raw/a.mov")
    assert facts.name == "raw/a.mov" and facts.version == generation and facts.size == 9
    assert facts.checksum.algorithm == "crc32c" and facts.checksum.value == "e3069283"
    assert facts.modified == "2026-12-19T01:02:03.456Z"
    assert facts.content_type == "video/quicktime"


def test_an_object_that_is_not_there_is_none():
    api, *_ = make()
    assert api.get_object("nope") is None


def test_an_object_without_a_crc_has_no_checksum():
    api, google, *_ = make()
    google.put("a")
    original = google.resource

    def bare(name):
        resource = original(name)
        del resource["crc32c"]
        return resource

    google.resource = bare
    assert api.get_object("a").checksum is None


# ------------------------------------------------------------------ names


@pytest.mark.parametrize("name", ["a b/c#d?e%f.mov", "ünï/ç.mov", "a//b", "/leading", "x+y&z=1"])
def test_object_names_are_url_encoded_as_one_segment(name):
    api, google, *_ = make()
    google.put(name)
    assert api.get_object(name).name == name
    url = google.calls[-1]["url"]
    tail = url.split("/o/", 1)[1]
    assert "/" not in tail and "?" not in tail and "#" not in tail and " " not in tail


# ------------------------------------------------------------------ listing


def test_a_listing_page_is_up_to_1000_objects_with_the_next_token():
    api, google, *_ = make()
    for i in range(1500):
        google.put(f"o{i:05d}")
    first, token = api.list_page(None)
    second, last = api.list_page(token)
    assert (len(first), len(second), last) == (1000, 500, None)
    assert token == "1000"
    assert google.calls[-1]["params"]["maxResults"] == 1000
    assert [f.name for f in first[:2]] == ["o00000", "o00001"]


def test_an_empty_bucket_lists_nothing():
    api, *_ = make()
    assert api.list_page(None) == ([], None)


def test_a_bucket_that_is_not_there_is_refused_with_its_own_code():
    api, google, *_ = make()
    google.bucket = "another"
    with pytest.raises(StoreRefused) as err:
        api.list_page(None)
    assert err.value.code == "BUCKET_NOT_FOUND"


# ------------------------------------------------------------------ media


def test_a_read_pins_the_generation_and_asks_for_the_range():
    api, google, store, _ = make()
    generation = google.put("a.mov", b"0123456789")
    facts = api.get_object("a.mov")
    data = b"".join(store.read_range(facts, 2, 6))
    assert data == b"2345"
    call = google.calls[-1]
    assert call["params"] == {"alt": "media", "generation": generation}
    assert call["headers"]["Range"] == "bytes=2-5"
    assert call["headers"]["Authorization"].startswith("Bearer ya29.")


def test_a_read_of_a_generation_that_is_gone_is_source_changed():
    api, google, store, _ = make()
    google.put("a.mov", b"0123456789")
    facts = api.get_object("a.mov")
    google.put("a.mov", b"new bytes!!")  # overwritten: the old generation is gone
    with pytest.raises(SourceChanged):
        store.read_range(facts, 0, 4)
    google.delete("a.mov")
    with pytest.raises(SourceChanged):
        store.read_range(facts, 0, 4)


def test_a_short_read_is_an_error_not_a_silent_truncation():
    api, google, store, _ = make()
    google.put("a.mov", b"0123456789")
    facts = api.get_object("a.mov")
    original = google.request

    def short(method, url, **kw):
        response = original(method, url, **kw)
        response._data = response._data[:2]
        return response

    google.request = short
    with pytest.raises(StoreRefused):
        b"".join(store.read_range(facts, 0, 6))


def test_a_server_that_ignores_the_range_is_refused():
    api, google, store, _ = make()
    google.put("a.mov", b"0123456789")
    facts = api.get_object("a.mov")
    original = google.request

    def ignore(method, url, **kw):
        response = original(method, url, **kw)
        response.status_code = 200
        return response

    google.request = ignore
    with pytest.raises(StoreRefused):
        b"".join(store.read_range(facts, 4, 8))


def test_the_response_is_closed_after_the_read():
    api, google, store, _ = make()
    google.put("a.mov", b"0123456789")
    facts = api.get_object("a.mov")
    original = google.request
    seen = []

    def spy(method, url, **kw):
        response = original(method, url, **kw)
        seen.append(response)
        return response

    google.request = spy
    b"".join(store.read_range(facts, 0, 10))
    assert seen[-1].closed


# ------------------------------------------------------------------ retries and refusals


def test_429_honours_retry_after_and_5xx_backs_off_then_answers():
    api, google, _, slept = make()
    google.put("a")
    google.storage_faults = [(429, {"Retry-After": "7"}), 503, 500]
    assert api.get_object("a").name == "a"
    assert len(slept) == 3 and slept[0] >= 7 and slept[1] >= 2 and slept[2] >= 4


def test_retries_are_bounded_then_the_store_is_unavailable():
    api, google, _, slept = make()
    google.put("a")
    google.storage_faults = [503] * 20
    with pytest.raises(StoreUnavailable):
        api.get_object("a")
    assert len(slept) == len(gcs_api.RETRY_DELAYS)


def test_a_network_error_is_retried_then_unavailable():
    api, google, _, slept = make()
    google.put("a")
    original = google.request
    state = {"n": 0}

    def flaky(method, url, **kw):
        if "storage" in url:
            state["n"] += 1
            raise ConnectionError("down")
        return original(method, url, **kw)

    google.request = flaky
    with pytest.raises(StoreUnavailable) as err:
        api.get_object("a")
    assert err.value.code == "ConnectionError" and state["n"] == len(gcs_api.RETRY_DELAYS) + 1


def test_a_403_is_a_refusal_not_a_retry():
    api, google, _, slept = make()
    google.put("a")
    google.storage_faults = [403]
    with pytest.raises(StoreRefused) as err:
        api.get_object("a")
    assert err.value.status == 403 and slept == []


def test_a_401_asks_for_a_new_token_and_tries_again_once():
    api, google, *_ = make()
    google.put("a")
    api.get_object("a")
    google.expire_token()  # Google stops accepting the cached token
    assert api.get_object("a").name == "a"
    assert len(google.tokens) == 2


def test_a_second_401_is_a_lost_sign_in():
    api, google, *_ = make()
    google.put("a")
    api.get_object("a")
    google.storage_faults = [401, 401]
    with pytest.raises(SignInLost):
        api.get_object("a")


def test_the_media_404_of_a_deleted_object_is_object_gone():
    api, google, *_ = make()
    google.put("a")
    generation = api.get_object("a").version
    google.delete("a")
    with pytest.raises(ObjectGone):
        api.read("a", generation, 0, 1)


def test_no_token_or_bytes_reach_the_logs_or_an_error(caplog):
    api, google, store, _ = make()
    google.put("secret.mov", b"TOP-SECRET-BYTES")
    facts = api.get_object("secret.mov")
    with caplog.at_level(logging.DEBUG):
        b"".join(store.read_range(facts, 0, 16))
        google.storage_faults = [403]
        with pytest.raises(StoreRefused) as err:
            api.get_object("secret.mov")
    text = caplog.text + str(err.value) + repr(err.value)
    assert "TOP-SECRET-BYTES" not in text and "ya29" not in text and "Bearer" not in text


# ------------------------------------------------------------------ check_access


def test_check_access_passes_when_the_role_can_read():
    *_, store, _ = make()
    assert [(c.name, c.status) for c in store.check_access()] == [
        ("sign_in", "pass"),
        ("read", "pass"),
    ]


def test_check_access_names_a_refused_sign_in_and_stops():
    google = FakeGoogle()
    google.sts_status = 400
    *_, store, _ = make(google)
    checks = store.check_access()
    assert [(c.name, c.status, c.code) for c in checks] == [("sign_in", "fail", "SIGN_IN_REFUSED")]
    assert "pool" in checks[0].message


def test_check_access_names_a_denied_read_and_a_missing_bucket():
    google = FakeGoogle()
    google.list_denied = True
    *_, store, _ = make(google)
    checks = store.check_access()
    assert (checks[1].name, checks[1].status, checks[1].code) == ("read", "fail", "READ_DENIED")
    google.list_denied = False
    google.bucket = "another"
    checks = store.check_access()
    assert checks[1].code == "BUCKET_NOT_FOUND"


def test_check_access_reports_an_unreachable_token_service_as_a_fail_row():
    google = FakeGoogle()
    google.sts_faults = [503] * 10
    *_, store, _ = make(google)
    checks = store.check_access()
    assert checks[0].status == "fail" and checks[0].name == "sign_in"


def test_the_audience_constant_matches_the_pool_of_the_short_id():
    assert AUDIENCE.endswith(f"medialake-{SHORT_ID}/providers/medialake-aws")
