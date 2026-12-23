"""Release flags: the catalog mirror, the pure resolve functions, the reader and the provider.

Every test that needs a flag injects its own catalog (the functions take it as an argument, or
the test patches ``RELEASE_FLAGS``), so the tests do not depend on the real catalog. No real
flag is ever added to ``contracts/release-flags/flags.json`` for a test.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from shared_utilities import release_flags
from shared_utilities.release_flags import (
    RELEASE_FLAGS,
    ReleaseFlag,
    ReleaseFlagReader,
    etag_for,
    ofrep_body,
    resolve_flags,
)

_CONTRACT_DIR = Path(__file__).resolve().parents[3] / "contracts" / "release-flags"

_CATALOG = (
    ReleaseFlag(
        key="new-agents-ui",
        default=False,
        owner="raverrr",
        remove_by="2027-03-31",
        description="The redesigned Agents screen.",
    ),
    ReleaseFlag(
        key="faster-search",
        default=True,
        owner="raverrr",
        remove_by="2027-04-30",
        description="The faster search path.",
    ),
)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ---------------------------------------------------------------------------
# The catalog mirror
# ---------------------------------------------------------------------------


def _json_catalog() -> dict:
    return json.loads((_CONTRACT_DIR / "flags.json").read_text())


def test_python_catalog_mirrors_the_json() -> None:
    expected = [
        (f["key"], f["default"], f["owner"], f["removeBy"], f["description"])
        for f in _json_catalog()["flags"]
    ]
    actual = [(f.key, f.default, f.owner, f.remove_by, f.description) for f in RELEASE_FLAGS]
    assert actual == expected


def test_the_json_validates_against_its_schema() -> None:
    schema = json.loads((_CONTRACT_DIR / "flags.schema.json").read_text())
    errors = list(Draft202012Validator(schema).iter_errors(_json_catalog()))
    assert errors == []


def test_no_flag_is_past_its_remove_by_date() -> None:
    today = date.today()
    late = [f.key for f in RELEASE_FLAGS if date.fromisoformat(f.remove_by) < today]
    assert late == [], f"flags past removeBy, delete them and the old code path: {late}"


def test_flag_keys_are_unique_and_kebab_case() -> None:
    keys = [f.key for f in RELEASE_FLAGS]
    assert len(keys) == len(set(keys))
    assert all(re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", k) and len(k) <= 64 for k in keys)


# ---------------------------------------------------------------------------
# resolve_flags: stored value beats default
# ---------------------------------------------------------------------------


def test_resolve_with_nothing_stored_uses_defaults_in_catalog_order() -> None:
    flags = resolve_flags({}, _CATALOG)
    assert [f["key"] for f in flags] == ["new-agents-ui", "faster-search"]
    assert [f["value"] for f in flags] == [False, True]
    assert [f["reason"] for f in flags] == ["DEFAULT", "DEFAULT"]
    assert [f["variant"] for f in flags] == ["off", "on"]


def test_resolve_entry_has_the_ofrep_shape_and_metadata() -> None:
    entry = resolve_flags(None, _CATALOG)[0]
    assert entry == {
        "key": "new-agents-ui",
        "value": False,
        "reason": "DEFAULT",
        "variant": "off",
        "metadata": {
            "default": False,
            "owner": "raverrr",
            "removeBy": "2027-03-31",
            "description": "The redesigned Agents screen.",
        },
    }


def test_a_stored_value_beats_the_default() -> None:
    flags = resolve_flags({"new-agents-ui": True, "faster-search": False}, _CATALOG)
    assert [f["value"] for f in flags] == [True, False]
    assert [f["reason"] for f in flags] == ["STATIC", "STATIC"]
    assert [f["variant"] for f in flags] == ["on", "off"]


def test_a_stored_value_equal_to_the_default_is_still_static() -> None:
    assert resolve_flags({"new-agents-ui": False}, _CATALOG)[0]["reason"] == "STATIC"


def test_a_stored_key_outside_the_catalog_is_ignored() -> None:
    flags = resolve_flags({"gone-flag": True}, _CATALOG)
    assert [f["key"] for f in flags] == ["new-agents-ui", "faster-search"]


@pytest.mark.parametrize("bad", ["true", 1, 0, None, {"a": 1}, [True]])
def test_a_stored_value_that_is_not_a_boolean_is_ignored(bad: object) -> None:
    flags = resolve_flags({"new-agents-ui": bad}, _CATALOG)
    assert flags[0]["value"] is False
    assert flags[0]["reason"] == "DEFAULT"


def test_resolve_reads_the_module_catalog_when_none_is_passed(monkeypatch) -> None:
    monkeypatch.setattr(release_flags, "RELEASE_FLAGS", _CATALOG)
    assert [f["key"] for f in resolve_flags({})] == ["new-agents-ui", "faster-search"]


# ---------------------------------------------------------------------------
# ETag and the OFREP body
# ---------------------------------------------------------------------------


def test_etag_is_stable_quoted_and_follows_the_values() -> None:
    first = etag_for(resolve_flags({}, _CATALOG))
    again = etag_for(resolve_flags({}, _CATALOG))
    flipped = etag_for(resolve_flags({"new-agents-ui": True}, _CATALOG))
    assert first == again
    assert first != flipped
    assert re.fullmatch(r'"[0-9a-f]{16,64}"', first)


def test_etag_of_an_empty_catalog_is_defined() -> None:
    assert re.fullmatch(r'"[0-9a-f]+"', etag_for([]))


def test_ofrep_body_is_the_raw_flags_object() -> None:
    flags = resolve_flags({}, _CATALOG)
    assert ofrep_body(flags) == {"flags": flags}


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


def _body(**values: bool) -> dict:
    return ofrep_body(resolve_flags(values, _CATALOG))


def test_reader_serves_from_cache_inside_sixty_seconds() -> None:
    clock = _Clock()
    calls: list[int] = []

    def fetch():
        calls.append(1)
        return _body(**{"new-agents-ui": True})

    reader = ReleaseFlagReader(fetch, catalog=_CATALOG, clock=clock)
    assert reader.read("new-agents-ui").value is True
    clock.now += 59
    assert reader.read("new-agents-ui").value is True
    assert len(calls) == 1


def test_reader_refreshes_after_sixty_seconds() -> None:
    clock = _Clock()
    bodies = [_body(**{"new-agents-ui": True}), _body(**{"new-agents-ui": False})]

    def fetch():
        return bodies.pop(0)

    reader = ReleaseFlagReader(fetch, catalog=_CATALOG, clock=clock)
    assert reader.read("new-agents-ui").value is True
    clock.now += 61
    assert reader.read("new-agents-ui").value is False


def test_reader_keeps_the_last_good_answer_when_a_refresh_fails() -> None:
    clock = _Clock()
    answers: list = [_body(**{"new-agents-ui": True}), None]

    def fetch():
        return answers.pop(0)

    reader = ReleaseFlagReader(fetch, catalog=_CATALOG, clock=clock)
    assert reader.read("new-agents-ui").value is True
    clock.now += 61
    assert reader.read("new-agents-ui").value is True


def test_reader_keeps_the_last_good_answer_when_fetch_raises() -> None:
    clock = _Clock()
    state = {"fail": False}

    def fetch():
        if state["fail"]:
            raise RuntimeError("boom")
        return _body(**{"new-agents-ui": True})

    reader = ReleaseFlagReader(fetch, catalog=_CATALOG, clock=clock)
    assert reader.read("new-agents-ui").value is True
    state["fail"] = True
    clock.now += 61
    assert reader.read("new-agents-ui").value is True


def test_reader_uses_the_catalog_default_when_it_never_read_anything() -> None:
    reader = ReleaseFlagReader(lambda: None, catalog=_CATALOG, clock=_Clock())
    assert reader.read("new-agents-ui").value is False
    assert reader.read("faster-search").value is True
    assert reader.read("faster-search").reason == "DEFAULT"


def test_reader_retries_a_failed_read_after_five_seconds_not_sixty() -> None:
    clock = _Clock()
    answers: list = [None, _body(**{"new-agents-ui": True})]

    def fetch():
        return answers.pop(0)

    reader = ReleaseFlagReader(fetch, catalog=_CATALOG, clock=clock)
    assert reader.read("new-agents-ui").value is False
    clock.now += 4
    assert reader.read("new-agents-ui").value is False  # error cache still holds
    clock.now += 2
    assert reader.read("new-agents-ui").value is True


def _read_failed_lines(capsys) -> list[dict]:
    """The EMF lines for the ``ReadFailed`` metric written to stdout so far."""
    lines = []
    for line in capsys.readouterr().out.splitlines():
        if line.startswith("{") and release_flags.READ_FAILED_METRIC in line:
            lines.append(json.loads(line))
    return lines


def test_a_failed_read_is_counted_once_per_try(capsys, monkeypatch) -> None:
    """A failed read answers the default and says nothing to the caller, so it must be
    counted: the platform alarm on this metric is the only thing that shows it."""
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "collections")
    clock = _Clock()
    reader = ReleaseFlagReader(lambda: None, catalog=_CATALOG, clock=clock)
    reader.read("new-agents-ui")
    reader.read("new-agents-ui")  # inside the 5 second error cache: no second try
    (line,) = _read_failed_lines(capsys)
    assert line[release_flags.READ_FAILED_METRIC] == 1
    assert line["Service"] == "collections"
    spec = line["_aws"]["CloudWatchMetrics"][0]
    assert spec["Namespace"] == release_flags.READ_FAILED_NAMESPACE == "MediaLake/ReleaseFlags"
    assert spec["Metrics"] == [{"Name": "ReadFailed", "Unit": "Count"}]
    # The empty set is the one the platform alarm watches; Service says which caller.
    assert spec["Dimensions"] == [[], ["Service"]]

    clock.now += 6
    reader.read("new-agents-ui")
    assert len(_read_failed_lines(capsys)) == 1


def test_a_read_that_raises_is_counted(capsys) -> None:
    def boom():
        raise RuntimeError("down")

    ReleaseFlagReader(boom, catalog=_CATALOG, clock=_Clock()).read("new-agents-ui")
    assert len(_read_failed_lines(capsys)) == 1


def test_a_malformed_answer_is_counted(capsys) -> None:
    ReleaseFlagReader(lambda: {"flags": "nope"}, catalog=_CATALOG, clock=_Clock()).read(
        "new-agents-ui"
    )
    assert len(_read_failed_lines(capsys)) == 1


def test_a_good_read_is_not_counted(capsys) -> None:
    reader = ReleaseFlagReader(
        lambda: _body(**{"new-agents-ui": True}), catalog=_CATALOG, clock=_Clock()
    )
    assert reader.read("new-agents-ui").value is True
    assert _read_failed_lines(capsys) == []


def test_the_service_name_falls_back_to_the_function_name(capsys, monkeypatch) -> None:
    monkeypatch.delenv("POWERTOOLS_SERVICE_NAME", raising=False)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "ml-dev-collections-api")
    ReleaseFlagReader(lambda: None, catalog=_CATALOG, clock=_Clock()).read("new-agents-ui")
    (line,) = _read_failed_lines(capsys)
    assert line["Service"] == "ml-dev-collections-api"


def test_a_metric_that_cannot_be_written_does_not_break_the_read(monkeypatch) -> None:
    class _Closed:
        def write(self, _text: str) -> int:
            raise ValueError("I/O operation on closed file")

        def flush(self) -> None:
            raise ValueError("I/O operation on closed file")

    monkeypatch.setattr("sys.stdout", _Closed())
    reader = ReleaseFlagReader(lambda: None, catalog=_CATALOG, clock=_Clock())
    assert reader.read("new-agents-ui").value is False


def test_reader_never_raises_on_a_malformed_body() -> None:
    for body in ({"flags": "nope"}, {"flags": [1, {"key": 3}]}, [], "x", {"nothing": 1}):
        reader = ReleaseFlagReader(lambda body=body: body, catalog=_CATALOG, clock=_Clock())
        assert reader.read("new-agents-ui").value is False


def test_reader_ignores_a_non_boolean_remote_value() -> None:
    body = {"flags": [{"key": "new-agents-ui", "value": "yes", "reason": "STATIC"}]}
    reader = ReleaseFlagReader(lambda: body, catalog=_CATALOG, clock=_Clock())
    assert reader.read("new-agents-ui").value is False


def test_reader_unknown_key_is_not_known() -> None:
    reader = ReleaseFlagReader(lambda: _body(), catalog=_CATALOG, clock=_Clock())
    assert reader.read("typo-flag") is None


# ---------------------------------------------------------------------------
# The OpenFeature provider and release_flag_enabled, through the real client
# ---------------------------------------------------------------------------


@pytest.fixture
def of_api(monkeypatch):
    """A clean OpenFeature registry around each test, with the injected catalog."""
    from openfeature import api

    monkeypatch.setattr(release_flags, "RELEASE_FLAGS", _CATALOG)
    api.clear_providers()
    yield api
    api.clear_providers()


def test_release_flag_enabled_reads_the_stored_value(of_api) -> None:
    release_flags.configure_release_flags(lambda: _body(**{"new-agents-ui": True}))
    assert release_flags.release_flag_enabled("new-agents-ui") is True


def test_release_flag_enabled_falls_back_to_the_catalog_default(of_api) -> None:
    release_flags.configure_release_flags(lambda: None)
    assert release_flags.release_flag_enabled("new-agents-ui") is False
    assert release_flags.release_flag_enabled("faster-search") is True


def test_release_flag_enabled_does_not_raise_when_fetch_raises(of_api) -> None:
    def fetch():
        raise OSError("down")

    release_flags.configure_release_flags(fetch)
    assert release_flags.release_flag_enabled("faster-search") is True


def test_an_unknown_key_raises_key_error_at_the_call(of_api) -> None:
    release_flags.configure_release_flags(lambda: _body())
    with pytest.raises(KeyError):
        release_flags.release_flag_enabled("typo-flag")


def test_release_flag_enabled_before_configure_uses_the_default(of_api) -> None:
    # No provider registered for the domain: the client's no-op provider answers with the
    # default passed in, which is the catalog default.
    assert release_flags.release_flag_enabled("faster-search") is True
    assert release_flags.release_flag_enabled("new-agents-ui") is False


def test_provider_reports_the_resolution_details(of_api) -> None:
    release_flags.configure_release_flags(lambda: _body(**{"new-agents-ui": True}))
    client = of_api.get_client(release_flags.OPENFEATURE_DOMAIN)
    details = client.get_boolean_details("new-agents-ui", False)
    assert details.value is True
    assert details.reason == "STATIC"
    assert details.variant == "on"
    assert details.error_code is None


def test_provider_answers_flag_not_found_for_a_key_outside_the_catalog(of_api) -> None:
    from openfeature.exception import ErrorCode

    release_flags.configure_release_flags(lambda: _body())
    client = of_api.get_client(release_flags.OPENFEATURE_DOMAIN)
    details = client.get_boolean_details("typo-flag", True)
    assert details.value is True
    assert details.error_code == ErrorCode.FLAG_NOT_FOUND


def test_provider_answers_type_mismatch_for_a_known_key_read_as_another_type(of_api) -> None:
    from openfeature.exception import ErrorCode

    release_flags.configure_release_flags(lambda: _body())
    client = of_api.get_client(release_flags.OPENFEATURE_DOMAIN)
    assert client.get_string_details("new-agents-ui", "x").error_code == ErrorCode.TYPE_MISMATCH
    assert client.get_integer_details("new-agents-ui", 1).error_code == ErrorCode.TYPE_MISMATCH
    assert client.get_float_details("new-agents-ui", 1.0).error_code == ErrorCode.TYPE_MISMATCH
    assert client.get_object_details("new-agents-ui", {}).error_code == ErrorCode.TYPE_MISMATCH
    assert client.get_string_details("typo-flag", "x").error_code == ErrorCode.FLAG_NOT_FOUND


def test_the_provider_is_registered_under_the_release_flags_domain(of_api) -> None:
    release_flags.configure_release_flags(lambda: _body())
    assert release_flags.OPENFEATURE_DOMAIN == "release-flags"
    assert of_api.get_provider_metadata("release-flags").name == "Media Lake release flags"


# ---------------------------------------------------------------------------
# signed_ofrep_fetch, with the HTTP call faked
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload: bytes, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


@pytest.fixture
def signed_env(monkeypatch):
    """Fake credentials, signing and the base URL; capture what is sent."""
    sent: dict = {}

    class _Creds:
        def get_frozen_credentials(self):
            return object()

    class _Session:
        def get_credentials(self):
            return _Creds()

    monkeypatch.setattr("botocore.session.Session", _Session)
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.test.invalid/v1")
    from shared_utilities import service_urls

    service_urls.reset_cache()

    def fake_sign(request, *, credentials=None, region=None):
        request.headers["Authorization"] = "signed"
        sent["signed"] = True
        return request

    monkeypatch.setattr("shared_utilities.service_signing.sign_platform_request", fake_sign)

    def fake_urlopen(request, timeout=None):
        sent["url"] = request.full_url
        sent["method"] = request.get_method()
        sent["headers"] = {k.lower(): v for k, v in request.header_items()}
        sent["data"] = request.data
        sent["timeout"] = timeout
        return sent["response"]

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    # A service reads a flag while it handles a request, so a tenant is in the context.
    from shared_utilities.request_context import (
        RequestContext,
        clear_request_context,
        set_request_context,
    )

    set_request_context(RequestContext(tenant_id="t-request"))
    yield sent
    clear_request_context()
    service_urls.reset_cache()


def test_signed_fetch_posts_to_the_config_route_and_returns_the_body(signed_env) -> None:
    body = {"flags": []}
    signed_env["response"] = _FakeResponse(json.dumps(body).encode())
    result = release_flags.signed_ofrep_fetch()()
    assert result == body
    assert signed_env["url"] == "https://api.test.invalid/v1/config/ofrep/v1/evaluate/flags"
    assert signed_env["method"] == "POST"
    assert signed_env["headers"]["authorization"] == "signed"
    assert signed_env["timeout"] == 5
    assert json.loads(signed_env["data"]) == {"context": {}}


def test_signed_fetch_calls_as_the_release_flags_reader(signed_env) -> None:
    """Every function reads flags as the one identity its role is bound to, whatever
    service it belongs to. The caller names nothing, so it cannot name the wrong service
    (which the authorizer answers with 401, and the reader with catalog defaults)."""
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    release_flags.signed_ofrep_fetch()()
    assert release_flags.RELEASE_FLAGS_READER_SERVICE == "release-flags-reader"
    assert signed_env["headers"]["x-source-service"] == "release-flags-reader"


def test_signed_fetch_takes_no_service_name() -> None:
    """One identity, so there is nothing to choose: a positional name is a mistake."""
    with pytest.raises(TypeError):
        release_flags.signed_ofrep_fetch("MediaService")  # type: ignore[arg-type,misc]


def test_signed_fetch_names_the_tenant_of_the_request_it_runs_in(signed_env) -> None:
    """The authorizer refuses a service call that names no tenant (401), so the read must
    name one. The answer is the same for every tenant; the tenant only places the call."""
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    assert release_flags.signed_ofrep_fetch()() == {"flags": []}
    assert signed_env["headers"]["x-tenant-id"] == "t-request"


def test_signed_fetch_signs_the_tenant_header(signed_env, monkeypatch) -> None:
    """The tenant header is set before signing, so the signature covers it."""
    seen: dict = {}

    def sign(request, *, credentials=None, region=None):
        seen["tenant_when_signed"] = request.headers.get("X-Tenant-ID")
        return request

    monkeypatch.setattr("shared_utilities.service_signing.sign_platform_request", sign)
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    release_flags.signed_ofrep_fetch()()
    assert seen["tenant_when_signed"] == "t-request"


def test_signed_fetch_takes_a_tenant_from_the_caller_when_given(signed_env) -> None:
    """A worker with no request context (a queue consumer) passes its own tenant."""
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    fetch = release_flags.signed_ofrep_fetch(tenant_id=lambda: "t-worker")
    assert fetch() == {"flags": []}
    assert signed_env["headers"]["x-tenant-id"] == "t-worker"


@pytest.mark.parametrize("tenant", [None, "", "   "])
def test_signed_fetch_makes_no_call_without_a_tenant(signed_env, tenant) -> None:
    """No tenant, no call: it would only be refused. The reader then answers the defaults."""
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    assert release_flags.signed_ofrep_fetch(tenant_id=lambda: tenant)() is None
    assert "url" not in signed_env


def test_signed_fetch_makes_no_call_outside_a_request(signed_env) -> None:
    from shared_utilities.request_context import clear_request_context

    clear_request_context()
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    assert release_flags.signed_ofrep_fetch()() is None
    assert "url" not in signed_env


def test_signed_fetch_returns_none_when_the_tenant_lookup_raises(signed_env) -> None:
    def boom() -> str:
        raise RuntimeError("no tenant here")

    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    assert release_flags.signed_ofrep_fetch(tenant_id=boom)() is None
    assert "url" not in signed_env


@pytest.mark.parametrize("exc", [OSError("x"), TimeoutError("t"), ValueError("v")])
def test_signed_fetch_returns_none_on_any_failure(signed_env, monkeypatch, exc) -> None:
    def boom(request, timeout=None):
        raise exc

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert release_flags.signed_ofrep_fetch()() is None


def test_signed_fetch_returns_none_on_a_non_json_body(signed_env) -> None:
    signed_env["response"] = _FakeResponse(b"<html>")
    assert release_flags.signed_ofrep_fetch()() is None


def test_signed_fetch_returns_none_without_a_base_url(signed_env, monkeypatch) -> None:
    from shared_utilities import service_urls

    monkeypatch.delenv("PLATFORM_API_BASE_URL")
    service_urls.reset_cache()
    assert release_flags.signed_ofrep_fetch()() is None


def test_a_missing_base_url_is_logged_as_an_error_that_names_the_variable(
    signed_env, monkeypatch, caplog
) -> None:
    """A function without the API address can never read a flag. That is a wiring fault,
    not a blip, so it is an ERROR line that says what to set, and no call is tried."""
    from shared_utilities import service_urls

    monkeypatch.delenv("PLATFORM_API_BASE_URL")
    service_urls.reset_cache()
    signed_env["response"] = _FakeResponse(json.dumps({"flags": []}).encode())
    with caplog.at_level("WARNING", logger="shared_utilities.release_flags"):
        assert release_flags.signed_ofrep_fetch()() is None
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "PLATFORM_API_BASE_URL" in errors[0].getMessage()
    assert "url" not in signed_env


def test_module_imports_without_openfeature(monkeypatch) -> None:
    """A Lambda that never reads a flag must not need the SDK at import time."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "sys.modules['openfeature'] = None\n"
        "import shared_utilities.release_flags as m\n"
        "assert m.resolve_flags({}, ()) == []\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": ":".join(sys.path)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
