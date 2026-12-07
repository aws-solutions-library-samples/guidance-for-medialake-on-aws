"""Client families and the redirect policy for each.

A *family* is one kind of MCP client (Claude Desktop, Claude Code, Amazon Quick ...) mapped
onto one public Cognito app client. The family decides how the client identifies itself
(a Client ID Metadata Document URL, or a stateless DCR registration) and which redirect
URIs it may be sent to. Every redirect the front honours is checked here, at authorize and
again at callback, so the front can never be an open redirector.

Loopback is honoured only for ``claude-code``: a hosted client's identity (claude.ai) must
never be redirected to an app on the user's machine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

#: CIMD URLs each vendor publishes for its clients (verified 2026-11-03).
CLAUDE_CIMD = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CLAUDE_CODE_CIMD = "https://claude.ai/oauth/claude-code-client-metadata"
CHATGPT_CIMD = "https://chatgpt.com/oauth/client.json"
CHATGPT_CIMD_PATTERN = re.compile(r"https://chatgpt\.com/oauth/[A-Za-z0-9_-]+/client\.json")
#: Amazon Quick publishes one CIMD per Quick account, on its regional host, and identifies
#: itself with it at /oauth/authorize (seen 2026-11-09). Its user guide still documents DCR
#: only, so the family accepts both.
QUICK_CIMD_PATTERN = re.compile(
    r"https://[a-z]{2}-[a-z]+-\d\.quicksight\.aws\.amazon\.com/account/[A-Za-z0-9_-]+/oauth/client"
)

# fullmatch, not match with ``$``: ``$`` also matches before a trailing newline, which
# would let ``...oauthcallback\n`` register and then be written into a Location header.
#: Quick's CIMD also lists https://quick.aws.com/sn/oauthcallback, its newer console host.
_QUICK_CALLBACK = re.compile(
    r"https://(?:[a-z]{2}-[a-z]+-\d\.quicksight\.aws\.amazon\.com|quick\.aws\.com)/sn/oauthcallback"
)
_CHATGPT_CALLBACK_ID = re.compile(r"https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]+")


def is_loopback_redirect(uri: str) -> bool:
    """``http://127.0.0.1:<any>/callback`` or ``http://localhost:<any>/callback``, nothing else.

    RFC 8252 ports vary per run. The path is fixed to what Claude Code's CIMD declares,
    and userinfo or a fragment makes it something other than a loopback callback.
    """
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    return (
        u.scheme == "http"
        and u.hostname in ("127.0.0.1", "localhost")
        and not u.username
        and not u.password
        and not u.fragment
        and not u.query
        and u.path == "/callback"
    )


def loopback_matches_registered(registered: str, actual: str) -> bool:
    """A CIMD registers ``http://localhost/callback``; the client sends a port. Same URI."""
    if registered == actual:
        return True
    if not is_loopback_redirect(actual):
        return False
    try:
        r, a = urlsplit(registered), urlsplit(actual)
    except ValueError:
        return False
    return r.scheme == a.scheme and r.hostname == a.hostname and r.path == a.path and not r.port


@dataclass(frozen=True)
class Family:
    name: str
    display_name: str
    cimd_urls: tuple[str, ...] = ()
    cimd_pattern: re.Pattern[str] | None = None
    dcr: bool = False
    _redirect_ok: object = field(default=None, repr=False, compare=False)

    def identifies(self, client_id: str) -> bool:
        if client_id in self.cimd_urls:
            return True
        return bool(self.cimd_pattern and self.cimd_pattern.fullmatch(client_id))

    def allows_redirect(self, uri: str) -> bool:
        return bool(self._redirect_ok(uri))  # type: ignore[operator]


FAMILIES: dict[str, Family] = {
    "claude": Family(
        "claude",
        "Claude",
        cimd_urls=(CLAUDE_CIMD,),
        _redirect_ok=lambda u: u == "https://claude.ai/api/mcp/auth_callback",
    ),
    "claude-code": Family(
        "claude-code",
        "Claude Code",
        cimd_urls=(CLAUDE_CODE_CIMD,),
        _redirect_ok=is_loopback_redirect,
    ),
    "chatgpt": Family(
        "chatgpt",
        "ChatGPT",
        cimd_urls=(CHATGPT_CIMD,),
        cimd_pattern=CHATGPT_CIMD_PATTERN,
        _redirect_ok=lambda u: (
            u == "https://chatgpt.com/connector_platform_oauth_redirect"
            or bool(_CHATGPT_CALLBACK_ID.fullmatch(u))
        ),
    ),
    "quick": Family(
        "quick",
        "Amazon Quick",
        cimd_pattern=QUICK_CIMD_PATTERN,
        dcr=True,
        _redirect_ok=lambda u: bool(_QUICK_CALLBACK.fullmatch(u)),
    ),
}


def family_for_cimd(client_id: str, enabled: frozenset[str]) -> Family | None:
    for name in enabled:
        fam = FAMILIES.get(name)
        if fam and fam.identifies(client_id):
            return fam
    return None


def dcr_family_for_redirects(redirect_uris: list[str], enabled: frozenset[str]) -> Family | None:
    """The one enabled DCR family that allows *every* requested redirect, else ``None``."""
    if not redirect_uris:
        return None
    for name in sorted(enabled):
        fam = FAMILIES.get(name)
        if fam and fam.dcr and all(fam.allows_redirect(u) for u in redirect_uris):
            return fam
    return None
