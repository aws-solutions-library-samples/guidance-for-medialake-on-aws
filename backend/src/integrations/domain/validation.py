"""Integration Service domain validation — pure Python, no AWS imports."""

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urlparse

from .models import AuthMethod
from .oauth_providers import OAuthProvider, provider_for

# --- Custom Exceptions ---


class InvalidCredentialsSchemaError(Exception):
    """Raised when credentials do not match the expected schema for an auth method."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)


class InvalidTokenUrlError(Exception):
    """Raised when a URL fails SSRF validation."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)


# --- Constants ---

SENSITIVE_FIELDS: set[str] = {
    "password",
    "apiKey",
    "clientSecret",
    "accessToken",
    "refreshToken",
    "externalId",
    # The Box app's webhook signing keys (``oauth_providers.BOX.extra_fields``).
    "webhookSigningKeyPrimary",
    "webhookSigningKeySecondary",
    # The single opaque field of a ``secure_value`` integration (a sensitive value
    # that is not an external-system credential — a salt, signing key, private
    # webhook URL). Without it here the stored secret would be echoed verbatim by
    # every read that masks credentials.
    "value",
}

AUTH_METHOD_SCHEMAS: dict[AuthMethod, dict] = {
    AuthMethod.BASIC_AUTH: {
        "required": ["username", "password"],
        "optional": [],
    },
    AuthMethod.API_KEY: {
        "required": ["apiKey"],
        "optional": ["headerName", "headerPrefix"],
    },
    AuthMethod.AWS_IAM_ROLE: {
        "required": ["roleArn"],
        "optional": ["externalId", "sessionDuration"],
    },
    AuthMethod.OAUTH2_CLIENT_CREDENTIALS: {
        "required": ["clientId", "clientSecret", "tokenUrl"],
        "optional": ["scopes", "audience", "endpoint"],
    },
    AuthMethod.OAUTH2_AUTHORIZATION_CODE: {
        "required": ["clientId", "clientSecret", "authorizationUrl", "tokenUrl"],
        "optional": ["redirectUri", "scopes"],
    },
    # ``secure_value`` integrations: exactly one opaque field, masked like any
    # other secret (see SENSITIVE_FIELDS).
    AuthMethod.OPAQUE: {
        "required": ["value"],
        "optional": [],
    },
}

BLOCKED_RANGES = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    # IPv6. Without these, ``https://[::1]/`` and any AAAA-only hostname pointing
    # at a private address bypassed the check entirely — the previous
    # ``gethostbyname`` path resolved IPv4 only.
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    # IPv4-mapped/compatible IPv6 (``::ffff:169.254.169.254``) — the mapped form
    # would otherwise skip the IPv4 ranges above.
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("64:ff9b::/96"),
]

#: Credential fields the sign-in flow and the refresh worker write. A person never
#: types them (the schema refuses them), and a rotation of the client credentials
#: carries them over (``services.IntegrationService.rotate_credentials``).
OAUTH_TOKEN_FIELDS: tuple[str, ...] = ("accessToken", "refreshToken", "tokenExpiresAt")

#: URL fields on an integration's credentials that are dereferenced by this
#: service and therefore must pass SSRF validation before they are stored.
URL_CREDENTIAL_FIELDS: tuple[str, ...] = ("tokenUrl", "authorizationUrl", "endpoint")


# --- Validation Functions ---


def _is_blocked_ip(ip_addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether ``ip_addr`` is in a blocked range or otherwise non-public."""
    if any(ip_addr in blocked for blocked in BLOCKED_RANGES):
        return True
    # Defence in depth: the stdlib flags loopback/link-local/private/reserved/
    # multicast/unspecified, catching ranges not enumerated above.
    return bool(
        ip_addr.is_private
        or ip_addr.is_loopback
        or ip_addr.is_link_local
        or ip_addr.is_reserved
        or ip_addr.is_multicast
        or ip_addr.is_unspecified
    )


def resolve_public_ips(hostname: str) -> list[str]:
    """Resolve ``hostname`` to public IPs, or raise if ANY record is non-public.

    Uses ``getaddrinfo`` so **both** A and AAAA records are considered, and checks
    **every** returned record rather than one. A hostname that resolves to a mix of
    public and private addresses is rejected outright: accepting it would let a
    caller win a DNS race to reach the private one.

    Returns:
        The list of validated public IP strings, in resolution order.

    Raises:
        InvalidTokenUrlError: If resolution fails or any record is non-public.
    """
    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as err:
        raise InvalidTokenUrlError(f"DNS resolution failed for hostname '{hostname}'") from err

    if not infos:
        raise InvalidTokenUrlError(f"DNS resolution returned no records for '{hostname}'")

    resolved: list[str] = []
    for info in infos:
        addr = info[4][0]
        try:
            ip_addr = ipaddress.ip_address(addr)
        except ValueError:
            raise InvalidTokenUrlError(
                f"Unparseable address '{addr}' for hostname '{hostname}'"
            ) from None
        if _is_blocked_ip(ip_addr):
            raise InvalidTokenUrlError(
                f"URL resolves to a non-public address ({addr}) — refusing to call it"
            )
        if addr not in resolved:
            resolved.append(addr)

    return resolved


def validate_ssrf_url(url: str) -> list[str]:
    """Validate that a URL is not targeting internal resources.

    Enforces HTTPS and rejects any hostname that resolves — on **any** A or AAAA
    record — to a private, loopback, link-local, CGNAT, or otherwise non-public
    address.

    Args:
        url: The URL to validate.

    Returns:
        The validated public IPs the hostname resolved to. Callers making the
        actual request should **pin** one of these rather than re-resolving, so a
        DNS entry that changes between validation and connection (rebinding /
        TOCTOU) cannot redirect the call to a private address.

    Raises:
        InvalidTokenUrlError: If the URL is not HTTPS, has no hostname, cannot be
            resolved, or resolves to a blocked address.
    """
    if not url:
        raise InvalidTokenUrlError("URL must not be empty")

    # urlparse (and .hostname) raise ValueError on some malformed inputs — an
    # unclosed IPv6 literal, a bad port. Uncaught, that surfaced as a 500 rather than
    # the validation error the caller should see.
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme
        hostname = parsed.hostname
    except ValueError as exc:
        raise InvalidTokenUrlError(f"URL could not be parsed: {exc}") from exc

    # Enforce HTTPS
    if scheme != "https":
        raise InvalidTokenUrlError(f"URL scheme must be HTTPS, got '{scheme}'")

    if not hostname:
        raise InvalidTokenUrlError("URL must contain a valid hostname")

    # A literal IP in the URL is validated directly — no DNS involved.
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if _is_blocked_ip(literal):
            raise InvalidTokenUrlError(
                f"URL targets a non-public address ({hostname}) — refusing to call it"
            )
        return [hostname]

    return resolve_public_ips(hostname)


def validate_credential_urls(credentials: dict) -> None:
    """SSRF-validate every URL field present in ``credentials``.

    Called on create and update so a hostile URL is rejected at the point of
    entry, not merely when a worker later dereferences it.

    Raises:
        InvalidTokenUrlError: If any URL field fails validation.
    """
    for field_name in URL_CREDENTIAL_FIELDS:
        if field_name not in credentials:
            continue
        value = credentials[field_name]
        if value in (None, ""):
            # Absent/empty is handled by the auth-method schema check, which decides
            # whether the field is required at all.
            continue
        if not isinstance(value, str):
            # A non-string (list, dict, int) previously fell through the isinstance
            # guard and skipped SSRF validation entirely, so a malformed payload
            # bypassed the check rather than being rejected.
            raise InvalidTokenUrlError(
                f"{field_name} must be a string URL, got {type(value).__name__}"
            )
        validate_ssrf_url(value)


def validate_type_auth_method(integration_type: Any, auth_method: AuthMethod) -> None:
    """Reject type/auth-method pairs that cannot mean anything.

    ``secure_value`` exists to hold a sensitive value with no external system, and
    ``opaque`` is the auth method with no external-auth semantics — the two only make
    sense together. Without this, ``secure_value`` + ``api_key`` produced a record the
    UI renders as a connection with header settings that nothing ever sends, and
    ``inference_provider`` + ``opaque`` produced a provider whose credential no adapter
    can use. Both persisted happily and failed later, at resolution time.

    Raises:
        InvalidCredentialsSchemaError: If the pair is contradictory.
    """
    type_value = getattr(integration_type, "value", integration_type)
    method_value = getattr(auth_method, "value", auth_method)

    if type_value == "secure_value" and method_value != "opaque":
        raise InvalidCredentialsSchemaError(
            "type 'secure_value' requires auth_method 'opaque' (it stores a value "
            f"rather than authenticating to a system), got '{method_value}'"
        )
    if method_value == "opaque" and type_value != "secure_value":
        raise InvalidCredentialsSchemaError(
            f"auth_method 'opaque' is only valid for type 'secure_value', got '{type_value}'"
        )


def validate_credentials_schema(
    auth_method: AuthMethod, credentials: dict, extra_fields: tuple[str, ...] = ()
) -> None:
    """Validate that credentials match the expected schema for the given auth method.

    Args:
        auth_method: The authentication method to validate against.
        credentials: Dictionary of credential key-value pairs.
        extra_fields: Optional fields a listed provider adds to the method's schema.

    Raises:
        InvalidCredentialsSchemaError: If required fields are missing or unknown fields present.
    """
    schema = AUTH_METHOD_SCHEMAS[auth_method]
    allowed_fields = set(schema["required"]) | set(schema["optional"]) | set(extra_fields)

    # Check required fields are present and non-empty
    for field in schema["required"]:
        if field not in credentials or not credentials[field]:
            raise InvalidCredentialsSchemaError(
                f"Missing required field '{field}' for auth method '{auth_method.value}'"
            )

    # Check for unknown fields
    unknown = set(credentials.keys()) - allowed_fields
    if unknown:
        raise InvalidCredentialsSchemaError(
            f"Unknown fields {unknown} for auth method '{auth_method.value}'"
        )


def validate_provider_credentials(
    provider: str | None,
    auth_method: AuthMethod,
    credentials: dict,
) -> None:
    """Apply provider-specific requirements on top of the generic auth schema.

    Only providers whose credential the platform itself sends somewhere fixed are
    checked here (Hugging Face). A connector's integration is checked against the
    connector type's declaration instead (``integration_reference``).
    """
    if (provider or "").casefold() == "huggingface":
        _validate_huggingface_credentials(auth_method, credentials)


def apply_provider_defaults(
    provider: str | None, auth_method: AuthMethod, credentials: dict
) -> dict:
    """The credential with a listed OAuth provider's fixed fields filled in.

    For a listed provider the person types the client id and secret (and the
    provider's optional extras) and nothing else; the authorize and token addresses
    and the scopes are the provider's. A typed one is refused rather than ignored,
    so a stored credential never differs from what the person believes they saved.
    Empty optional extras are dropped: an empty webhook key means "not set".

    An unlisted provider's credential is returned unchanged.

    Raises:
        InvalidCredentialsSchemaError: wrong auth method, or a field the person
            may not set.
    """
    listed: OAuthProvider | None = provider_for(provider)
    if listed is None:
        return credentials
    if auth_method is not AuthMethod.OAUTH2_AUTHORIZATION_CODE:
        raise InvalidCredentialsSchemaError(
            f"provider '{listed.name}' requires auth_method 'oauth2_authorization_code'"
        )
    typed = {k: v for k, v in credentials.items() if k not in listed.extra_fields or v}
    unknown = set(typed) - {"clientId", "clientSecret", *listed.extra_fields}
    if unknown:
        raise InvalidCredentialsSchemaError(
            f"provider '{listed.name}' takes only clientId, clientSecret"
            f"{''.join(', ' + f for f in listed.extra_fields)}; remove {sorted(unknown)}"
        )
    return {**typed, **listed.defaults()}


def checked_credentials(provider: str | None, auth_method: AuthMethod, credentials: dict) -> dict:
    """Every credential rule, in one call; returns the credential to store.

    Create, update and rotate all go through here, so the three cannot differ.
    URL fields are checked as typed: a listed provider's defaults are fixed and
    re-checked by whatever calls them.
    """
    prepared = apply_provider_defaults(provider, auth_method, credentials)
    listed = provider_for(provider)
    validate_credentials_schema(auth_method, prepared, listed.extra_fields if listed else ())
    validate_provider_credentials(provider, auth_method, credentials)
    validate_credential_urls(credentials)
    return prepared


# --- Credential Masking ---


def mask_credential_value(value: str) -> str:
    """Mask a credential value to a FIXED-SHAPE string.

    The mask deliberately hides the secret's length: any value shorter than
    8 characters returns exactly ``"********"``, and longer values return
    ``"********"`` plus the last 3 characters. This is NOT
    ``shared_utilities.mask_sensitive`` (which preserves length by emitting
    one asterisk per hidden character): a length-preserving mask leaks the
    key length, and for very short secrets — e.g. a 1-character value of
    ``"*"`` — can even echo the secret back verbatim. The
    ``test_property_credential_masking`` suite pins both properties (fixed
    shape; masked output never equals the input).

    Args:
        value: The credential string to mask.

    Returns:
        ``"********"`` for values shorter than 8 characters (and for empty
        input), otherwise ``"********"`` + the last 3 characters.
    """
    if not value or len(value) < 8:
        return "********"
    return f"********{value[-3:]}"


def mask_credentials(credentials: dict) -> dict:
    """Mask all sensitive fields in a credentials dictionary.

    Non-sensitive fields pass through unchanged. The original dict is not mutated.

    Args:
        credentials: Dictionary of credential key-value pairs.

    Returns:
        New dictionary with sensitive fields masked.
    """
    masked = {}
    for key, value in credentials.items():
        if key in SENSITIVE_FIELDS and isinstance(value, str):
            masked[key] = mask_credential_value(value)
        else:
            masked[key] = value
    return masked


_NODE_TYPE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HOST_LABEL = r"(?!-)[a-z0-9-]{1,63}(?<!-)"
_HOST = re.compile(rf"^(\*\.)?{_HOST_LABEL}(\.{_HOST_LABEL})+$")


def normalize_node_types(values: list[str] | None) -> list[str]:
    """Kebab-case node ids, deduplicated in order.

    Raises:
        InvalidCredentialsSchemaError: a value is not a node id (the routes answer 400).
    """
    out: list[str] = []
    for raw in values or []:
        value = str(raw).strip().lower()
        if not _NODE_TYPE.fullmatch(value):
            raise InvalidCredentialsSchemaError(
                f"'{raw}' is not a node type (kebab-case, like http-request)"
            )
        if value not in out:
            out.append(value)
    return out


def normalize_allowed_hosts(values: list[str] | None) -> list[str]:
    """Hostnames or ``*.domain`` patterns, lower-cased, deduplicated in order.

    A host, not a URL: no scheme, port, path or IP literal. ``*`` alone is refused —
    an empty list already means "no host rule".
    """
    out: list[str] = []
    for raw in values or []:
        value = str(raw).strip().lower().rstrip(".")
        try:
            ipaddress.ip_address(value)
            is_ip = True
        except ValueError:
            is_ip = False
        if is_ip or not _HOST.fullmatch(value) or value.split(".")[-1].isdigit():
            raise InvalidCredentialsSchemaError(
                f"'{raw}' is not a host. Use a name like api.example.com or *.example.com"
            )
        if value not in out:
            out.append(value)
    return out


#: A Hugging Face inference token: ``hf_`` and 30 or more letters and digits.
HF_TOKEN_RE = re.compile(r"^hf_[A-Za-z0-9]{30,}$")


def _validate_huggingface_credentials(auth_method: AuthMethod, credentials: dict) -> None:
    """A Hugging Face inference token, sent only as ``Authorization: Bearer``.

    No header name or prefix override and no endpoint: the Models Service sends the
    token to ``router.huggingface.co`` and ``huggingface.co/api/whoami-v2`` only, so a
    field that could redirect it or change how it is sent is refused here.
    """
    if auth_method is not AuthMethod.API_KEY:
        raise InvalidCredentialsSchemaError("provider 'huggingface' requires auth_method 'api_key'")
    extra = set(credentials) - {"apiKey"}
    if extra:
        raise InvalidCredentialsSchemaError(
            f"provider 'huggingface' takes only 'apiKey'; remove {sorted(extra)}"
        )
    if not HF_TOKEN_RE.fullmatch(str(credentials.get("apiKey") or "").strip()):
        # Never echo the value: it may be a real token in the wrong place.
        raise InvalidCredentialsSchemaError(
            "provider 'huggingface' needs a Hugging Face token: 'hf_' followed by "
            "30 or more letters and digits"
        )
