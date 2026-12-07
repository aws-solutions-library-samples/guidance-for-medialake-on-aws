"""The Gateway URL must be safe before the user's token is forwarded to it.

`build_gateway_mcp_client` sends the caller's access token to `GATEWAY_MCP_URL` as
a bearer credential, and the only check was that the value was non-empty. A plain
`http://` endpoint would therefore put a live token on the wire in clear text.

Failing closed costs the turn its tools, which is visible and recoverable. Sending
the credential in clear does not fail at all, which is why this fails closed.
"""

from __future__ import annotations

import pytest

import tools


class TestUrlsThatAreRejected:
    @pytest.mark.parametrize(
        "url",
        [
            "http://gateway.example.com/mcp",
            "http://10.0.0.5/mcp",
            "http://gateway.internal:8080/mcp",
        ],
    )
    def test_remote_http_is_refused(self, url, monkeypatch):
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", url)
        assert tools.build_gateway_mcp_client("jwt-abc") is None

    @pytest.mark.parametrize("url", ["ftp://gateway.example.com/mcp", "gateway.example.com/mcp", "/mcp"])
    def test_a_url_with_no_usable_scheme_or_host_is_refused(self, url, monkeypatch):
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", url)
        assert tools.build_gateway_mcp_client("jwt-abc") is None

    def test_an_empty_url_is_refused(self, monkeypatch):
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "")
        assert tools.build_gateway_mcp_client("jwt-abc") is None


class TestUrlsThatAreAllowed:
    @pytest.mark.parametrize(
        "url",
        [
            "https://gw-abc.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp",
            # Loopback http is a developer running the Gateway on their own machine;
            # the token does not cross a network.
            "http://localhost:8080/mcp",
            "http://127.0.0.1:8080/mcp",
        ],
    )
    def test_the_guard_lets_them_through(self, url):
        # Asserted on the predicate rather than the client, because constructing the
        # real MCPClient needs the strands/mcp packages, which the unit environment
        # stubs. What matters here is that the guard is not the thing rejecting it.
        assert tools._is_secure_gateway_url(url) is True

    def test_a_missing_token_is_still_refused_for_an_https_url(self, monkeypatch):
        # The token check must remain independent of the transport check.
        monkeypatch.setattr(tools, "GATEWAY_MCP_URL", "https://gateway.example.com/mcp")
        assert tools.build_gateway_mcp_client("") is None
