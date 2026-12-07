"""Errors the OAuth front answers with. RFC 6749 codes only, never Cognito's bodies."""

from __future__ import annotations


class OAuthFrontError(Exception):
    """An error that maps to an OAuth error response.

    ``code`` is the RFC 6749 / 7591 / 8707 error code the client sees. ``status`` is
    the HTTP status. ``safe_description`` is short and contains nothing from the
    request, so it can be returned to the client and logged.
    """

    def __init__(self, code: str, safe_description: str = "", *, status: int = 400) -> None:
        super().__init__(code if not safe_description else f"{code}: {safe_description}")
        self.code = code
        self.safe_description = safe_description
        self.status = status


class InvalidClient(OAuthFrontError):
    def __init__(self, safe_description: str = "unknown client") -> None:
        super().__init__("invalid_client", safe_description, status=401)


class InvalidGrant(OAuthFrontError):
    def __init__(self, safe_description: str = "") -> None:
        super().__init__("invalid_grant", safe_description)


class InvalidRequest(OAuthFrontError):
    def __init__(self, safe_description: str = "") -> None:
        super().__init__("invalid_request", safe_description)


class InvalidRedirect(OAuthFrontError):
    """The redirect URI is not one this client may use. Never redirected to."""

    def __init__(self, safe_description: str = "redirect_uri is not allowed") -> None:
        super().__init__("invalid_redirect_uri", safe_description)


class InvalidTarget(OAuthFrontError):
    """RFC 8707: the ``resource`` named is not this MCP server."""

    def __init__(self) -> None:
        super().__init__("invalid_target", "resource must be this MCP server")
