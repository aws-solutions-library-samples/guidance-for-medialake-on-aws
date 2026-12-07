"""In Lambda, getaddrinfo can raise OSError(EBUSY) rather than gaierror, which
once turned an MCP server registration into a 502. Any resolver error is
"does not resolve" (422 at the route), never an unhandled error."""

from __future__ import annotations

import errno
import socket

import pytest


@pytest.mark.parametrize(
    "error",
    [
        OSError(errno.EBUSY, "Device or resource busy"),
        socket.gaierror(-2, "Name or service not known"),
    ],
)
def test_a_resolver_error_is_resolve_failed(monkeypatch, error):
    from domain.tools_registry import ResolveFailed
    from infra import toolregistry_service

    def boom(*_a, **_k):
        raise error

    monkeypatch.setattr(toolregistry_service.socket, "getaddrinfo", boom)
    with pytest.raises(ResolveFailed):
        toolregistry_service.resolve("mcp.example.com")
