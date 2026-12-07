"""The discovery documents the front serves (RFC 9728 and RFC 8414)."""

from __future__ import annotations

SCOPE = "medialake"


def protected_resource_metadata(host: str) -> dict:
    base = f"https://{host}"
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        # Advertised so clients that need a scope list have one; not enforced anywhere.
        # Authority comes from the user's Media Lake permissions.
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata(host: str) -> dict:
    base = f"https://{host}"
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
        "scopes_supported": [SCOPE],
    }
