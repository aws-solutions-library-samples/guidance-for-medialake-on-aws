"""Egress probe: runs inside one private subnet with the Lambda security group.

Invoked by ``handler.probe`` during the ``CoreStack`` deploy. For each host it resolves
the name and completes a TLS handshake on 443, reporting where it failed (``dns`` or
``connect``) so the deploy error says what to fix. Standard library only.
"""

from __future__ import annotations

import socket
import ssl
import time
from typing import Any

_TIMEOUT_SECONDS = 6


def check(host: str) -> dict[str, Any]:
    started = time.monotonic()
    try:
        address = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)[0][4][0]
    except OSError as e:
        return {"ok": False, "stage": "dns", "error": f"{type(e).__name__}: {e}"}
    try:
        with socket.create_connection((host, 443), timeout=_TIMEOUT_SECONDS) as sock:
            context = ssl.create_default_context()
            with context.wrap_socket(sock, server_hostname=host):
                pass
    except (OSError, ssl.SSLError) as e:
        return {
            "ok": False,
            "stage": "connect",
            "address": address,
            "error": f"{type(e).__name__}: {e}",
        }
    return {"ok": True, "address": address, "ms": int((time.monotonic() - started) * 1000)}


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    return {host: check(host) for host in event.get("hosts", [])}
