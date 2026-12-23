"""Space preferences: the four /me routes, through the real handler, against moto.

Each rule has a test that fails when the rule is removed: the 16 KB cap, the 200-item cap
(and that an overwrite at the cap works), the key and Space id characters, the user and
tenant isolation, the pagination cursor binding, and the verbatim return of the value.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

TABLE = "test-me-space-prefs"


def _event(method, path, *, user="u-1", tenant="t-1", query=None, body=None, principal="user"):
    return {
        "resource": "/me/{proxy+}",
        "path": path,
        "httpMethod": method,
        "headers": {"Content-Type": "application/json"},
        "queryStringParameters": query,
        "requestContext": {
            "requestId": "r-1",
            "authorizer": {"userId": user, "tenantId": tenant, "principalType": principal},
        },
        "body": None if body is None else json.dumps(body),
        "isBase64Encoded": False,
    }


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import handler as me_handler
        from repository import MeRepository
        from routes import space_preferences

        monkeypatch.setattr(space_preferences, "_repository", MeRepository(TABLE))

        def call(method, path, **kwargs):
            ctx = MagicMock()
            ctx.function_name, ctx.memory_limit_in_mb = "me-api", 512
            ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:me-api"
            ctx.aws_request_id = "req-1"
            response = me_handler.handler(_event(method, path, **kwargs), ctx)
            body = json.loads(response["body"]) if response["body"] else None
            return response["statusCode"], body

        call.table = table
        yield call


def _put(api, space, key, value, **kw):
    return api("PUT", f"/me/spaces/{space}/prefs/{key}", body={"value": value}, **kw)


def _keys(body):
    return [i["key"] for i in body["data"]["items"]]


def _page(api, space="agents", **kw):
    return api("GET", f"/me/spaces/{space}/prefs", **kw)


# 1. write, read, list, delete -------------------------------------------------


def test_write_read_list_delete(api):
    status, body = _put(api, "agents", "tabs", {"open": [1, 2]})
    assert status == 200
    assert body["data"]["value"] == {"open": [1, 2]}

    status, body = api("GET", "/me/spaces/agents/prefs/tabs")
    assert (status, body["data"]["key"], body["data"]["value"]) == (200, "tabs", {"open": [1, 2]})
    assert body["data"]["spaceId"] == "agents"

    status, body = _page(api)
    assert status == 200 and _keys(body) == ["tabs"]

    assert api("DELETE", "/me/spaces/agents/prefs/tabs")[0] == 204
    assert api("GET", "/me/spaces/agents/prefs/tabs")[0] == 404
    assert api("DELETE", "/me/spaces/agents/prefs/tabs")[0] == 404


def test_the_value_comes_back_exactly_as_written(api):
    value = {"snake_key": 1, "nested": {"other_key": None}, "n": 1.5, "big": 12345678901234567890}
    _put(api, "agents", "k", value)
    _, body = api("GET", "/me/spaces/agents/prefs/k")
    assert body["data"]["value"] == value  # no camelCase conversion, nulls and numbers kept
    _, listed = _page(api)
    assert listed["data"]["items"][0]["value"] == value


@pytest.mark.parametrize("value", [None, 0, False, "", [], "text", [1, {"a": 2}]])
def test_any_json_value_is_stored(api, value):
    assert _put(api, "agents", "k", value)[0] == 200
    assert api("GET", "/me/spaces/agents/prefs/k")[1]["data"]["value"] == value


def test_a_body_without_a_value_is_refused(api):
    status, _ = api("PUT", "/me/spaces/agents/prefs/k", body={"other": 1})
    assert status == 400


def test_list_by_prefix_and_a_second_page(api):
    for n in range(7):
        _put(api, "agents", f"session-{n}", n)
    _put(api, "agents", "other", 1)

    query = {"prefix": "session-", "pageSize": "3"}
    status, first = _page(api, query=query)
    assert status == 200
    assert _keys(first) == ["session-0", "session-1", "session-2"]
    assert first["data"]["pagination"]["hasMore"] is True

    _, second = _page(api, query={**query, "cursor": first["data"]["pagination"]["nextCursor"]})
    assert _keys(second) == ["session-3", "session-4", "session-5"]
    _, third = _page(api, query={**query, "cursor": second["data"]["pagination"]["nextCursor"]})
    assert _keys(third) == ["session-6"]
    assert third["data"]["pagination"]["hasMore"] is False
    assert third["data"]["pagination"]["nextCursor"] is None


def test_a_page_that_ends_exactly_has_no_next_page(api):
    for n in range(3):
        _put(api, "agents", f"k{n}", n)
    _, body = _page(api, query={"pageSize": "3"})
    assert body["data"]["pagination"]["hasMore"] is False


def test_a_space_id_that_starts_another_does_not_leak_into_its_list(api):
    _put(api, "agents", "k", 1)
    _put(api, "agents-two", "k2", 2)
    assert _keys(_page(api)[1]) == ["k"]


def test_a_cursor_from_another_space_is_refused(api):
    for n in range(3):
        _put(api, "agents-two", f"k{n}", n)
    _put(api, "agents", "k", 1)
    _, page = _page(api, "agents-two", query={"pageSize": "1"})
    cursor = page["data"]["pagination"]["nextCursor"]
    assert _page(api, query={"cursor": cursor})[0] == 400


def test_a_cursor_from_another_user_is_refused(api):
    for n in range(3):
        _put(api, "agents", f"k{n}", n, user="u-2")
    _, page = _page(api, user="u-2", query={"pageSize": "1"})
    cursor = page["data"]["pagination"]["nextCursor"]
    assert _page(api, user="u-1", query={"cursor": cursor})[0] == 400


def test_a_cursor_that_is_not_one_is_refused(api):
    assert _page(api, query={"cursor": "garbage!!"})[0] == 400


# 1b. isolation ---------------------------------------------------------------


def test_a_second_user_cannot_read_list_overwrite_or_delete(api):
    _put(api, "agents", "k", "mine", user="u-1")
    assert api("GET", "/me/spaces/agents/prefs/k", user="u-2")[0] == 404
    assert _keys(_page(api, user="u-2")[1]) == []
    assert api("DELETE", "/me/spaces/agents/prefs/k", user="u-2")[0] == 404
    _put(api, "agents", "k", "theirs", user="u-2")
    assert api("GET", "/me/spaces/agents/prefs/k", user="u-1")[1]["data"]["value"] == "mine"


def test_a_second_tenant_cannot_read_list_or_delete(api):
    _put(api, "agents", "k", "mine", tenant="t-1")
    assert api("GET", "/me/spaces/agents/prefs/k", tenant="t-2")[0] == 404
    assert _keys(_page(api, tenant="t-2")[1]) == []
    assert api("DELETE", "/me/spaces/agents/prefs/k", tenant="t-2")[0] == 404
    assert api("GET", "/me/spaces/agents/prefs/k", tenant="t-1")[0] == 200


def test_the_same_user_in_two_tenants_has_separate_items(api):
    _put(api, "agents", "k", "one", tenant="t-1")
    _put(api, "agents", "k", "two", tenant="t-2")
    assert api("GET", "/me/spaces/agents/prefs/k", tenant="t-1")[1]["data"]["value"] == "one"
    assert api("GET", "/me/spaces/agents/prefs/k", tenant="t-2")[1]["data"]["value"] == "two"


def test_the_request_cannot_name_another_user(api):
    # A user id in the query is not read; the item lands in the caller's own partition.
    api("PUT", "/me/spaces/agents/prefs/k", body={"value": 1}, query={"userId": "u-2"})
    assert api("GET", "/me/spaces/agents/prefs/k", user="u-2")[0] == 404
    assert api("GET", "/me/spaces/agents/prefs/k", user="u-1")[0] == 200
    # An extra body field is refused, not read.
    assert api("PUT", "/me/spaces/agents/prefs/k", body={"value": 1, "userId": "u-2"})[0] == 400


@pytest.mark.parametrize("principal", ["api_key", "service"])
def test_a_caller_that_is_not_a_signed_in_user_is_refused(api, principal):
    assert _put(api, "agents", "k", 1, principal=principal)[0] == 403
    assert _page(api, principal=principal)[0] == 403


def test_items_sit_in_the_users_partition_under_the_space_sort_key(api):
    _put(api, "agents", "k", 1)
    keys = {(i["PK"], i["SK"]) for i in api.table.scan()["Items"]}
    assert keys == {("TENANT#t-1#USER#u-1", "SPACEPREF#agents#k")}


# 2. caps ----------------------------------------------------------------------


def _value_of_size(n: int) -> str:
    return "x" * (n - 2)  # json adds two quotes


def test_an_item_of_16_kb_is_stored_and_one_byte_more_is_refused(api):
    assert _put(api, "agents", "k", _value_of_size(16 * 1024))[0] == 200
    assert _put(api, "agents", "k2", _value_of_size(16 * 1024 + 1))[0] == 413
    assert api("GET", "/me/spaces/agents/prefs/k2")[0] == 404


def test_the_size_is_counted_in_bytes_not_characters(api):
    assert _put(api, "agents", "k", "é" * 8190)[0] == 200  # 16382 bytes
    assert _put(api, "agents", "k2", "é" * 8200)[0] == 413  # 8202 characters, 16402 bytes


def test_a_refused_overwrite_keeps_the_old_value(api):
    _put(api, "agents", "k", "old")
    assert _put(api, "agents", "k", _value_of_size(16 * 1024 + 1))[0] == 413
    assert api("GET", "/me/spaces/agents/prefs/k")[1]["data"]["value"] == "old"


def test_the_201st_item_in_a_space_is_refused_and_an_overwrite_at_the_cap_works(api):
    for n in range(200):
        assert _put(api, "agents", f"k{n:03d}", n)[0] == 200
    assert _put(api, "agents", "k200", 200)[0] == 409
    assert api("GET", "/me/spaces/agents/prefs/k200")[0] == 404
    assert _put(api, "agents", "k000", "again")[0] == 200  # overwrite at the cap
    assert api("GET", "/me/spaces/agents/prefs/k000")[1]["data"]["value"] == "again"


def test_the_cap_is_per_space_and_per_user_and_per_tenant(api):
    for n in range(200):
        _put(api, "agents", f"k{n:03d}", n)
    assert _put(api, "agents-two", "k", 1)[0] == 200  # another Space, longer name
    assert _put(api, "other", "k", 1)[0] == 200
    assert _put(api, "agents", "k", 1, user="u-2")[0] == 200
    assert _put(api, "agents", "k", 1, tenant="t-2")[0] == 200


def test_deleting_an_item_frees_a_slot(api):
    for n in range(200):
        _put(api, "agents", f"k{n:03d}", n)
    assert _put(api, "agents", "new", 1)[0] == 409
    api("DELETE", "/me/spaces/agents/prefs/k000")
    assert _put(api, "agents", "new", 1)[0] == 200


def test_the_count_reads_past_one_page_of_large_items(api):
    # 200 items of 16 KB are over 3 MB, so the counting query needs more than one page.
    big = _value_of_size(16 * 1024)
    for n in range(200):
        assert _put(api, "agents", f"k{n:03d}", big)[0] == 200
    assert _put(api, "agents", "new", 1)[0] == 409


# 2a. ids and keys --------------------------------------------------------------


def test_the_reserved_id_holds_the_last_used_space(api):
    assert _put(api, "shell", "last-space", "agents")[0] == 200
    assert api("GET", "/me/spaces/shell/prefs/last-space")[1]["data"]["value"] == "agents"


@pytest.mark.parametrize("key", ["-lead", ".dot", "a b", "k" * 129])
def test_a_key_outside_the_charset_is_refused(api, key):
    assert _put(api, "agents", key, 1)[0] == 400
    assert api.table.scan()["Items"] == []


@pytest.mark.parametrize("key", ["a%23b", "a%2Fb"])
def test_an_encoded_hash_or_slash_in_a_key_stores_nothing(api, key):
    assert _put(api, "agents", key, 1)[0] in (400, 404)
    assert api.table.scan()["Items"] == []


def test_a_key_with_a_hash_is_refused_by_the_rule():
    from models import check_space_pref_key

    with pytest.raises(ValueError):
        check_space_pref_key("a#b")


@pytest.mark.parametrize("key", ["a", "A1", "a.b", "a:b", "a_b", "a-b", "k" * 128])
def test_a_key_inside_the_charset_is_accepted(api, key):
    assert _put(api, "agents", key, 1)[0] == 200


@pytest.mark.parametrize("space", ["A", "a", "-a", "a--b", "a_b", "x" * 33, "Agents"])
def test_a_space_id_of_the_wrong_shape_is_refused(api, space):
    assert _put(api, space, "k", 1)[0] == 400
    assert _page(api, space)[0] == 400


def test_a_prefix_outside_the_charset_is_refused(api):
    assert _page(api, query={"prefix": "a#b"})[0] == 400


@pytest.mark.parametrize("size", ["0", "101", "x"])
def test_a_page_size_out_of_range_is_refused(api, size):
    assert _page(api, query={"pageSize": size})[0] == 422  # the framework's own check


def test_a_value_that_is_not_json_is_refused(api):
    from repository import MeRepository

    from shared_utilities.exceptions import ValidationError

    repo = MeRepository(TABLE)
    with pytest.raises(ValidationError):
        repo.put_space_preference("t-1", "u-1", "agents", "k", float("nan"))
    with pytest.raises(ValidationError):
        repo.put_space_preference("t-1", "u-1", "agents", "k", {"a": object()})


# 6. no scan --------------------------------------------------------------------


def test_no_read_or_write_scans(api, monkeypatch):
    from routes import space_preferences

    table = space_preferences._repository._table

    def _no_scan(*_a, **_k):
        raise AssertionError("scan")

    monkeypatch.setattr(type(table), "scan", _no_scan)
    _put(api, "agents", "k", 1)
    assert api("GET", "/me/spaces/agents/prefs/k")[0] == 200
    assert _page(api)[0] == 200
    assert api("DELETE", "/me/spaces/agents/prefs/k")[0] == 204


def test_the_repository_source_never_scans_for_space_preferences():
    import inspect

    from repository import MeRepository

    for name in (
        "put_space_preference",
        "get_space_preference",
        "list_space_preferences",
        "delete_space_preference",
        "_space_pref_count",
    ):
        assert ".scan(" not in inspect.getsource(getattr(MeRepository, name))


# Gaps found by the retest -------------------------------------------------------


def test_the_cap_of_a_space_does_not_count_the_items_of_a_longer_space_name(api):
    # The reverse direction of the per-space test: 200 items in `agents-two` must not fill `agents`.
    for n in range(200):
        _put(api, "agents-two", f"k{n:03d}", n)
    assert _put(api, "agents", "first", 1)[0] == 200


def test_the_16_kb_edge_is_counted_on_compact_json_for_an_object_with_spaces(api):
    # The request body carries the JSON spaces of ``json.dumps`` (``{"k": "x"}``); only the
    # compact form (``{"k":"x"}``) is counted.
    def obj(compact_bytes: int) -> dict:
        return {"k": "x" * (compact_bytes - 8)}  # compact: {"k":"..."} is 8 bytes plus the text

    assert _put(api, "agents", "edge", obj(16 * 1024))[0] == 200
    assert _put(api, "agents", "over", obj(16 * 1024 + 1))[0] == 413


def test_a_body_nested_so_deep_that_the_json_parse_overflows_is_a_400(api):
    deep = "[" * 100_000 + "]" * 100_000
    event = _event("PUT", "/me/spaces/agents/prefs/k")
    event["body"] = '{"value": ' + deep + "}"
    import handler as me_handler

    ctx = MagicMock()
    ctx.function_name, ctx.memory_limit_in_mb = "me-api", 512
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:me-api"
    ctx.aws_request_id = "req-1"
    response = me_handler.handler(event, ctx)
    assert response["statusCode"] == 400
    assert api.table.scan()["Items"] == []


@pytest.mark.parametrize("bad", ["agents\n", "\nagents", "agents "])
def test_a_space_id_or_key_with_a_stray_newline_or_space_is_refused_by_the_rule(bad):
    from models import check_space_id, check_space_pref_key, check_space_pref_prefix

    with pytest.raises(ValueError):
        check_space_id(bad)
    with pytest.raises(ValueError):
        check_space_pref_key(bad)
    with pytest.raises(ValueError):
        check_space_pref_prefix(bad)


# Paths as a browser sends them -----------------------------------------------
# The tests above put raw keys such as ``a:b`` into ``path``. A browser never does: the client
# builds ``me/spaces/${encodeURIComponent(spaceId)}/prefs/${encodeURIComponent(key)}``
# (frontend/src/features/spaces/preferences.ts), and API Gateway REST keeps those escapes in
# ``path``, which Powertools matches and hands over undecoded. So ``tabs:<id>`` reached the key
# check as ``tabs%3A<id>`` and every Agents tab read and write was a 400 (dev5).


def _browser(segment: str) -> str:
    """JavaScript's encodeURIComponent."""
    from urllib.parse import quote

    return quote(segment, safe="-_.!~*'()")


#: Every (Space id, key) the shell and the shipped Spaces use, and the prefix each lists by.
CLIENT_KEYS = [
    ("agents", "tabs:sess_877b39fda5704e2e9231bfa97d3e7fa6", "tabs:"),  # useSessionTabs tabsKey
    ("shell", "last-space", "last"),  # rememberLastSpace / useLastUsedSpace
    ("starter", "compact", ""),  # the starter Space's useSpacePreference('compact')
]


@pytest.mark.parametrize(("space", "key", "prefix"), CLIENT_KEYS)
def test_every_client_key_round_trips_through_the_browser_encoding(api, space, key, prefix):
    item = f"/me/spaces/{_browser(space)}/prefs/{_browser(key)}"
    assert api("PUT", item, body={"value": {"open": ["t1"]}})[0] == 200
    status, body = api("GET", item)
    assert (status, body["data"]["key"], body["data"]["value"]) == (200, key, {"open": ["t1"]})
    # API Gateway hands the query string over decoded (dev5: ?prefix=tabs%3A is a 200).
    status, body = api("GET", f"/me/spaces/{_browser(space)}/prefs", query={"prefix": prefix})
    assert status == 200 and _keys(body) == [key]
    assert api("DELETE", item)[0] == 204
    assert api("GET", item)[0] == 404
    assert api.table.scan()["Items"] == []


def test_a_browser_encoded_key_and_its_raw_form_name_one_item(api):
    raw = "tabs:sess_1"
    assert _put(api, "agents", _browser(raw), 1)[0] == 200
    assert _put(api, "agents", raw, 2)[0] == 200
    assert api("GET", f"/me/spaces/agents/prefs/{_browser(raw)}")[1]["data"]["value"] == 2
    assert [i["SK"] for i in api.table.scan()["Items"]] == ["SPACEPREF#agents#tabs:sess_1"]


@pytest.mark.parametrize(
    "key",
    ["tabs%253Asess_1", "a%23b", "a%2Fb", "a%20b", "%2Dlead", "a%0A"],
)
def test_a_key_is_decoded_once_and_then_checked(api, key):
    # Decoded once: %253A stays %3A, %23 is #, %2F is /, %20 a space, %2D a leading dash.
    assert _put(api, "agents", key, 1)[0] == 400
    assert api.table.scan()["Items"] == []


@pytest.mark.parametrize("space", ["%61gents", "agents%2Fx", "agents%23"])
def test_a_space_id_is_decoded_once_and_then_checked(api, space):
    status = _put(api, space, "k", 1)[0]
    if space == "%61gents":  # %61 is "a": the same Space as "agents"
        assert status == 200
        assert api.table.scan()["Items"][0]["SK"] == "SPACEPREF#agents#k"
    else:
        assert status in (400, 404)
        assert api.table.scan()["Items"] == []
