"""The Gateway transport import must survive an `mcp` rename.

WHY THIS TEST EXISTS
--------------------
`mcp` 2.x renamed the streamable-HTTP client factory from `streamablehttp_client`
to `streamable_http_client`. `tools.py` imported the old name, caught the
resulting ImportError, and returned None — which downgraded the agent from the
whole MediaLake API to a single local tool while it went on answering users and
telling them their requests were impossible. It ran that way in a deployed
environment for a day.

The rename is a property of the module's attributes, so a stub module reproduces
it exactly and this can be asserted without either version installed. That
matters: the container's own `requirements.txt` pins one version, so a test that
only exercised the installed one would prove nothing about the case that broke.

The rename was only HALF the hazard. In the pinned 1.30.0 the two spellings are
not the same function: the newer `streamable_http_client` takes a pre-built
`http_client` and REJECTS `headers=`, while the legacy `streamablehttp_client`
takes `headers=`. Resolving the name is therefore not enough — the transport must
be opened by what the resolved factory actually accepts, or every turn dies with
`TypeError: ... unexpected keyword argument 'headers'`. `TestTransportForwardsAuth`
pins that, using stubs whose SIGNATURES mirror the real ones (an earlier version
of these tests used `**_kw` stubs, which silently accepted `headers=` and let the
bug ship).
"""

from __future__ import annotations

import sys
import types

import pytest
import tools


def _module(**attrs) -> types.ModuleType:
    module = types.ModuleType("mcp.client.streamable_http")
    for name, value in attrs.items():
        setattr(module, name, value)
    return module


class TestBothSpellingsResolve:
    def test_the_mcp_2x_name_resolves(self):
        def streamable_http_client(**_kw):
            return "transport-2x"

        module = _module(streamable_http_client=streamable_http_client)
        assert tools._resolve_streamable_http_client(module) is streamable_http_client

    def test_the_mcp_1x_name_resolves(self):
        def streamablehttp_client(**_kw):
            return "transport-1x"

        module = _module(streamablehttp_client=streamablehttp_client)
        assert tools._resolve_streamable_http_client(module) is streamablehttp_client

    def test_the_newer_name_wins_when_a_version_exports_both(self):
        # mcp 1.30.0 — the pinned version — is a transition release exporting
        # both. Preferring the 2.x spelling means the eventual bump changes
        # nothing here, rather than silently switching which symbol is used at
        # the moment the old one disappears.
        def streamable_http_client(**_kw):
            return "new"

        def streamablehttp_client(**_kw):
            return "old"

        module = _module(
            streamable_http_client=streamable_http_client,
            streamablehttp_client=streamablehttp_client,
        )
        assert tools._resolve_streamable_http_client(module) is streamable_http_client


class TestTransportForwardsAuth:
    """`_open_streamable_http` must forward the bearer token under EITHER signature.

    These stubs mirror the REAL parameter lists of the two `mcp` factories, which
    is the whole point: the previous `**_kw` stubs accepted `headers=` no matter
    what and so proved the transport worked when against the pinned version it did
    not. `headers` presence is the exact discriminator `_open_streamable_http`
    uses, so the stubs must differ on it the way the real functions do.
    """

    def test_the_legacy_headers_signature_receives_the_bearer_token(self):
        captured = {}

        # Mirrors mcp<2 `streamablehttp_client(url, headers=..., timeout=..., ...)`.
        def streamablehttp_client(*, url, headers=None, timeout=None):
            captured["url"] = url
            captured["headers"] = headers
            return "legacy-transport"

        result = tools._open_streamable_http(
            streamablehttp_client, "https://gw.example.com/mcp", "JWT-A"
        )
        assert result == "legacy-transport"
        assert captured["url"] == "https://gw.example.com/mcp"
        assert captured["headers"] == {"Authorization": "Bearer JWT-A"}

    def test_the_new_http_client_signature_gets_a_client_carrying_the_token(self, monkeypatch):
        captured = {}

        # Mirrors mcp 1.30.0/2.x `streamable_http_client(url, *, http_client=...,
        # terminate_on_close=...)`: no `headers` parameter at all, so passing one
        # is the TypeError that took the agent down.
        def streamable_http_client(*, url, http_client=None, terminate_on_close=True):
            captured["url"] = url
            captured["http_client"] = http_client
            return "new-transport"

        # `_open_streamable_http` imports create_mcp_http_client from mcp on the
        # new-name path; the unit env has no mcp, so stand one in.
        made = {}

        def create_mcp_http_client(headers=None, timeout=None, auth=None):
            made["headers"] = headers
            return f"httpx-client<{headers}>"

        fake_mod = types.ModuleType("mcp.client.streamable_http")
        fake_mod.create_mcp_http_client = create_mcp_http_client
        monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
        monkeypatch.setitem(sys.modules, "mcp.client", types.ModuleType("mcp.client"))
        monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", fake_mod)

        result = tools._open_streamable_http(
            streamable_http_client, "https://gw.example.com/mcp", "JWT-B"
        )
        assert result == "new-transport"
        assert captured["url"] == "https://gw.example.com/mcp"
        # The token rode on the constructed client, NOT on a headers= kwarg.
        assert made["headers"] == {"Authorization": "Bearer JWT-B"}
        assert captured["http_client"] == "httpx-client<{'Authorization': 'Bearer JWT-B'}>"


class TestAnUnknownLayoutFailsLoudly:
    def test_it_raises_importerror_when_neither_name_is_present(self):
        with pytest.raises(ImportError):
            tools._resolve_streamable_http_client(_module(something_else=lambda: None))

    def test_the_error_names_what_the_installed_version_does_export(self):
        # The next rename should be diagnosable from the message alone. A bare
        # AttributeError says a name is missing; what a reader needs is which
        # names ARE there, because that identifies the version and the fix.
        module = _module(some_other_client=lambda: None, create_mcp_http_client=lambda: None)
        with pytest.raises(ImportError) as excinfo:
            tools._resolve_streamable_http_client(module)

        message = str(excinfo.value)
        assert "some_other_client" in message
        assert "create_mcp_http_client" in message
        assert "streamable_http_client" in message
        assert "streamablehttp_client" in message

    def test_a_non_callable_attribute_does_not_satisfy_the_lookup(self):
        # A module that exports the NAME as something other than a function is
        # not usable as a transport factory, and treating it as one would fail
        # later and further away, inside the run.
        with pytest.raises(ImportError):
            tools._resolve_streamable_http_client(_module(streamable_http_client="not callable"))


class TestLosingTheGatewayIsReportedNotWhispered:
    """A configured-but-unusable Gateway must be an error and a metric."""

    @pytest.fixture(autouse=True)
    def _isolate(self, monkeypatch):
        # The reported-reason dedupe is module state; a test must not inherit it
        # from whichever test ran first.
        monkeypatch.setattr(tools, "_reported_reasons", set())
        self.published: list[str] = []
        monkeypatch.setattr(tools, "_publish_unavailable_metric", self.published.append)

    def test_an_insecure_url_publishes_the_metric(self, monkeypatch):
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "http://gateway.example.com/mcp")
        assert tools.build_gateway_mcp_client("jwt") is None
        assert self.published == [tools.REASON_INSECURE_URL]

    def test_a_missing_jwt_publishes_the_metric(self, monkeypatch):
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "https://gateway.example.com/mcp")
        assert tools.build_gateway_mcp_client("") is None
        assert self.published == [tools.REASON_MISSING_JWT]

    def test_an_import_failure_publishes_the_metric(self, monkeypatch):
        # No `mcp` package in the unit environment, so this is the real path.
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "https://gateway.example.com/mcp")
        assert tools.build_gateway_mcp_client("jwt") is None
        assert self.published == [tools.REASON_IMPORT_FAILED]

    def test_an_unconfigured_gateway_is_not_reported_as_a_failure(self, monkeypatch):
        # The workflow runtime deploys with no GATEWAY_MCP_URL on purpose. Alarming
        # on that would train everyone to ignore the alarm that matters.
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "")
        assert tools.build_gateway_mcp_client("jwt") is None
        assert self.published == []

    def test_the_same_reason_publishes_once_per_process(self, monkeypatch):
        # The import failure is deterministic for the life of a container, so
        # without dedupe every turn would republish it.
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "https://gateway.example.com/mcp")
        for _ in range(4):
            tools.build_gateway_mcp_client("jwt")
        assert self.published == [tools.REASON_IMPORT_FAILED]

    def test_the_log_line_carries_a_stable_marker(self, monkeypatch, caplog):
        # The marker is what a human greps and what the runbook names, so it is
        # asserted rather than left to prose.
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "https://gateway.example.com/mcp")
        with caplog.at_level("ERROR", logger="interface-agent.tools"):
            tools.build_gateway_mcp_client("jwt")
        assert tools.TOOLS_UNAVAILABLE_MARKER in caplog.text


class TestTheMetricIdentityIsPinned:
    """Infra alarms on these exact strings; a rename here must break a test."""

    def test_namespace_and_metric_name_are_unchanged(self):
        # infra/constructs/domain/agents_service.py duplicates these because the
        # container source is not importable from infra. If you change them,
        # change them there too — infra's own test asserts the pair matches.
        assert tools.METRIC_NAMESPACE == "MediaLake"
        assert tools.METRIC_NAME == "InterfaceAgentGatewayToolsUnavailable"

    def test_the_reason_vocabulary_stays_a_small_closed_set(self):
        # Each reason becomes a CloudWatch dimension VALUE. An unbounded set of
        # them is an unbounded number of custom metrics and therefore a bill.
        reasons = {
            tools.REASON_INSECURE_URL,
            tools.REASON_MISSING_JWT,
            tools.REASON_IMPORT_FAILED,
            tools.REASON_CLIENT_CONSTRUCTION_FAILED,
        }
        assert len(reasons) == 4
        assert all(r.islower() and " " not in r for r in reasons)
