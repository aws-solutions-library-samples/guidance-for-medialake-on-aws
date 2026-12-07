"""Fakes for the OAuth front suite: a local signer/sealer, a CIMD source, a Cognito stub."""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from typing import Any

import pytest

from mcp_oauth_front.domain.cimd import ClientMetadata
from mcp_oauth_front.domain.families import CLAUDE_CIMD, CLAUDE_CODE_CIMD
from mcp_oauth_front.domain.flow import Flow, FrontConfig
from mcp_oauth_front.domain.tokens import Tokens

HOST = "media.example.test"
COGNITO_DOMAIN = "ml2-dev-x.auth.us-east-1.amazoncognito.com"
CLIENT_IDS = {"claude": "cog-claude", "claude-code": "cog-claude-code", "quick": "cog-quick"}


class LocalSigner:
    def __init__(self) -> None:
        self.key = os.urandom(32)

    def mac(self, data: bytes) -> bytes:
        return hmac.new(self.key, data, hashlib.sha256).digest()

    def verify(self, data: bytes, mac: bytes) -> bool:
        return hmac.compare_digest(self.mac(data), mac)


class LocalSealer:
    """Authenticated 'encryption' adequate for tests: MAC-then-xor with a key stream."""

    def __init__(self) -> None:
        self.key = os.urandom(32)

    def _stream(self, nonce: bytes, n: int) -> bytes:
        out = b""
        i = 0
        while len(out) < n:
            out += hashlib.sha256(self.key + nonce + i.to_bytes(4, "big")).digest()
            i += 1
        return out[:n]

    def seal(self, data: bytes, context: str) -> bytes:
        nonce = os.urandom(12)
        ct = bytes(a ^ b for a, b in zip(data, self._stream(nonce, len(data)), strict=True))
        tag = hmac.new(self.key, context.encode() + nonce + ct, hashlib.sha256).digest()
        return nonce + tag + ct

    def unseal(self, blob: bytes, context: str) -> bytes | None:
        if len(blob) < 44:
            return None
        nonce, tag, ct = blob[:12], blob[12:44], blob[44:]
        if not hmac.compare_digest(
            tag, hmac.new(self.key, context.encode() + nonce + ct, hashlib.sha256).digest()
        ):
            return None
        return bytes(a ^ b for a, b in zip(ct, self._stream(nonce, len(ct)), strict=True))


QUICK_CIMD = "https://us-east-1.quicksight.aws.amazon.com/account/EXAMPLEquickAccountId0000000000000000000000/oauth/client"

CIMD_DOCS = {
    CLAUDE_CIMD: ClientMetadata(
        CLAUDE_CIMD, "Claude", ("https://claude.ai/api/mcp/auth_callback",)
    ),
    CLAUDE_CODE_CIMD: ClientMetadata(
        CLAUDE_CODE_CIMD, "Claude Code", ("http://localhost/callback", "http://127.0.0.1/callback")
    ),
    # The document Quick serves for one Quick account (fetched 2026-11-09).
    QUICK_CIMD: ClientMetadata(
        QUICK_CIMD,
        "Amazon Quick",
        (
            "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback",
            "https://staging.quicksight.example/sn/oauthcallback",
            "https://quick.aws.com/sn/oauthcallback",
        ),
    ),
}


class FakeCimd:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, url: str) -> ClientMetadata:
        self.calls.append(url)
        if url in CIMD_DOCS:
            return CIMD_DOCS[url]
        raise ValueError("cimd fetch 403")


@dataclass
class FakeCognito:
    """Remembers the codes and refresh tokens it issued, and checks PKCE like Cognito does."""

    verifiers: dict[str, str] = field(default_factory=dict)  # cognito code -> expected verifier
    refresh_tokens: set[str] = field(default_factory=set)
    exchanges: list[dict[str, str]] = field(default_factory=list)
    revoked: list[tuple[str, str]] = field(default_factory=list)
    issued = 0

    def issue_code(self, verifier: str) -> str:
        code = f"cog-code-{len(self.verifiers)}"
        self.verifiers[code] = verifier
        return code

    def exchange(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        self.exchanges.append(dict(form))
        if form["grant_type"] == "authorization_code":
            want = self.verifiers.pop(form.get("code", ""), None)
            if want is None:
                return 400, {"error": "invalid_grant"}
            if want != form.get("code_verifier"):
                return 400, {"error": "invalid_request"}  # what Cognito really answers
        else:
            rt = form.get("refresh_token", "")
            if rt not in self.refresh_tokens:
                return 400, {"error": "invalid_grant"}
            self.refresh_tokens.discard(rt)  # rotation
        self.issued += 1
        new_rt = f"rt-{self.issued}"
        self.refresh_tokens.add(new_rt)
        return 200, {
            "access_token": f"at-{self.issued}",
            "id_token": f"idt-{self.issued}",
            "refresh_token": new_rt,
            "expires_in": 3600,
            "token_type": "Bearer",
        }

    def revoke(self, token: str, cognito_client_id: str) -> None:
        self.revoked.append((token, cognito_client_id))


@pytest.fixture
def cognito() -> FakeCognito:
    return FakeCognito()


@pytest.fixture
def cimd() -> FakeCimd:
    return FakeCimd()


@pytest.fixture
def tokens() -> Tokens:
    return Tokens(LocalSigner(), LocalSealer())


@pytest.fixture
def cfg() -> FrontConfig:
    return FrontConfig(
        host=HOST,
        cognito_domain=COGNITO_DOMAIN,
        cognito_client_ids=CLIENT_IDS,
        enabled_families=frozenset({"claude", "claude-code", "quick"}),
        deployment_name="Example News Media Lake",
    )


@pytest.fixture
def flow(cfg, tokens, cimd, cognito) -> Flow:
    return Flow(cfg, tokens, cimd, cognito)
