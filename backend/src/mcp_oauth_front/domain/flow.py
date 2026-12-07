"""The OAuth front's flow, as decisions on plain data.

Every endpoint is a method returning a :class:`Response`. Network and crypto come in
through the ports below, so the whole flow is unit-testable with fakes. Nothing here logs;
the handler does, from the ``outcome`` each response carries.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

from . import metadata
from .cimd import ClientMetadata
from .errors import (
    InvalidClient,
    InvalidGrant,
    InvalidRedirect,
    InvalidRequest,
    InvalidTarget,
    OAuthFrontError,
)
from .families import (
    FAMILIES,
    Family,
    dcr_family_for_redirects,
    family_for_cimd,
    is_loopback_redirect,
    loopback_matches_registered,
)
from .tokens import Tokens, make_dcr_client_id, open_dcr_client_id

STATE_TTL_MS = 10 * 60 * 1000
CONSENT_TTL_MS = 5 * 60 * 1000
CODE_TTL_MS = 60 * 1000
#: Prefix of the per-transaction browser cookie: ``__Host-mlo_txn_<id>``. One cookie per
#: sign-in rather than one for the front, so two sign-ins in one browser inside ten minutes
#: (Claude Desktop and Claude Code, say) do not make the first fail with "did not start
#: here". The id rides in ``state`` and in the consent CSRF token; the value is the nonce.
TXN_COOKIE_PREFIX = "__Host-mlo_txn_"


def txn_cookie_name(txn: str) -> str:
    return f"{TXN_COOKIE_PREFIX}{txn}"


COGNITO_SCOPES = "openid email profile"


# --- ports -------------------------------------------------------------------


class CimdSource(Protocol):
    def fetch(self, url: str) -> ClientMetadata: ...


class CognitoTokens(Protocol):
    def exchange(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        """POST to Cognito's token endpoint; returns (status, json)."""

    def revoke(self, token: str, cognito_client_id: str) -> None: ...


@dataclass(frozen=True)
class FrontConfig:
    host: str  # public host clients use, e.g. media.example.com
    cognito_domain: str  # e.g. prefix.auth.us-east-1.amazoncognito.com
    cognito_client_ids: dict[str, str]  # family -> Cognito app client id
    enabled_families: frozenset[str]
    deployment_name: str = "Media Lake"
    #: Host Cognito redirects the browser to after sign-in. Defaults to ``host``. Set to
    #: the front's own API hostname when the public host is not known at deploy time
    #: (CloudFront domains are assigned on first deploy, after the Cognito clients
    #: exist): Cognito then returns the browser to the API directly, which serves
    #: the consent page and sends the client to its redirect. One extra hop the user
    #: does not see, and no dependency of Cognito on the public host.
    callback_host: str | None = None

    @property
    def base(self) -> str:
        return f"https://{self.host}"

    @property
    def callback(self) -> str:
        return f"https://{(self.callback_host or self.host).rstrip('/')}/oauth/callback"

    @property
    def resource(self) -> str:
        return f"{self.base}/mcp"


# --- responses ----------------------------------------------------------------


def _origin(url: str) -> str:
    """``scheme://host[:port]`` of a validated redirect URI, for a CSP source."""
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


@dataclass
class Response:
    status: int
    body: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    cookies: list[str] = field(default_factory=list)
    outcome: str = ""
    family: str = ""

    @staticmethod
    def json(status: int, obj: dict[str, Any], **kw: Any) -> Response:
        import json

        return Response(
            status,
            json.dumps(obj, separators=(",", ":")),
            {"content-type": "application/json", "cache-control": "no-store"},
            **kw,
        )

    @staticmethod
    def redirect(url: str, **kw: Any) -> Response:
        return Response(302, "", {"location": url, "cache-control": "no-store"}, **kw)

    @staticmethod
    def page(
        status: int, body_html: str, *, form_action_origins: tuple[str, ...] = (), **kw: Any
    ) -> Response:
        """An HTML page with a strict CSP.

        ``form_action_origins``: for the consent page only. Chromium applies ``form-action``
        to the *redirect target* of a form submission as well, so with ``'self'`` alone the
        302 from ``/oauth/consent`` to the client's redirect URI is blocked and Allow does
        nothing (seen in headless Chromium against a test deployment). The consent page therefore lists
        the one validated redirect origin next to ``'self'``.
        """
        form_action = " ".join(("'self'", *form_action_origins))
        return Response(
            status,
            body_html,
            {
                "content-type": "text/html; charset=utf-8",
                "cache-control": "no-store",
                "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; "
                f"form-action {form_action}; frame-ancestors 'none'",
                "x-frame-options": "DENY",
                "x-content-type-options": "nosniff",
                "referrer-policy": "no-referrer",
            },
            **kw,
        )


def _clear_cookie(txn: str) -> str:
    return f"{txn_cookie_name(txn)}=; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"


def _nonce_for(cookies: Mapping[str, str] | None, txn: str | None) -> str | None:
    if not cookies or not txn or not _TXN_ID.fullmatch(txn):
        return None
    return cookies.get(txn_cookie_name(txn)) or None


_TXN_ID = re.compile(r"[A-Za-z0-9_-]{8,24}")


@dataclass(frozen=True)
class ResolvedClient:
    family: Family
    client_id: str
    kind: str  # "cimd" | "dcr"
    name: str
    redirect_uris: tuple[str, ...]

    def redirect_registered(self, uri: str) -> bool:
        if self.kind == "cimd":
            return any(loopback_matches_registered(r, uri) for r in self.redirect_uris)
        return uri in self.redirect_uris


class Flow:
    def __init__(self, cfg: FrontConfig, tokens: Tokens, cimd: CimdSource, cognito: CognitoTokens):
        self.cfg, self.tokens, self.cimd, self.cognito = cfg, tokens, cimd, cognito

    # --- discovery ----------------------------------------------------------
    def protected_resource(self) -> Response:
        r = Response.json(200, metadata.protected_resource_metadata(self.cfg.host), outcome="ok")
        r.headers["cache-control"] = "public, max-age=300"
        return r

    def authorization_server(self) -> Response:
        r = Response.json(200, metadata.authorization_server_metadata(self.cfg.host), outcome="ok")
        r.headers["cache-control"] = "public, max-age=300"
        return r

    # --- clients -------------------------------------------------------------
    def resolve_client(self, client_id: str | None) -> ResolvedClient:
        if not client_id or not isinstance(client_id, str):
            raise InvalidClient()
        if client_id.startswith("dcr."):
            reg = open_dcr_client_id(self.tokens, client_id)
            fam = FAMILIES.get(reg["f"]) if reg else None
            if not reg or not fam or fam.name not in self.cfg.enabled_families:
                raise InvalidClient()
            return ResolvedClient(
                fam, client_id, "dcr", reg.get("n") or fam.display_name, tuple(reg["r"])
            )
        fam = family_for_cimd(client_id, self.cfg.enabled_families)
        if fam is None:
            raise InvalidClient()
        try:
            doc = self.cimd.fetch(client_id)
        except Exception as e:  # fetch or validation failure: reason is safe, not the doc
            raise InvalidClient(f"client metadata unavailable: {e}") from e
        return ResolvedClient(fam, client_id, "cimd", doc.client_name, doc.redirect_uris)

    def register(self, body: dict[str, Any]) -> Response:
        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not all(isinstance(u, str) for u in uris):
            return self._oauth_error(
                InvalidRedirect("redirect_uris required"), outcome="register_bad_redirect"
            )
        method = body.get("token_endpoint_auth_method", "none")
        if method != "none":
            return self._oauth_error(
                OAuthFrontError("invalid_client_metadata", "public clients only"),
                outcome="register_confidential",
            )
        fam = dcr_family_for_redirects(uris, self.cfg.enabled_families)
        if fam is None:
            return self._oauth_error(InvalidRedirect(), outcome="register_bad_redirect")
        name = (
            body.get("client_name")
            if isinstance(body.get("client_name"), str)
            else fam.display_name
        )
        client_id = make_dcr_client_id(self.tokens, fam.name, uris, name)
        return Response.json(
            201,
            {
                "client_id": client_id,
                "client_id_issued_at": int(__import__("time").time()),
                "redirect_uris": uris,
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "client_name": name,
            },
            outcome="ok",
            family=fam.name,
        )

    # --- authorize -----------------------------------------------------------
    def authorize(self, q: dict[str, str]) -> Response:
        """Validate, then redirect to Cognito. Any failure is a page, never a redirect."""
        try:
            if q.get("response_type") != "code":
                raise InvalidRequest("response_type must be code")
            if not q.get("code_challenge") or q.get("code_challenge_method") != "S256":
                raise InvalidRequest("PKCE S256 is required")
            client = self.resolve_client(q.get("client_id"))
            ru = q.get("redirect_uri") or ""
            if not client.family.allows_redirect(ru) or not client.redirect_registered(ru):
                raise InvalidRedirect()
            if q.get("resource") not in (None, "", self.cfg.resource):
                raise InvalidTarget()
        except OAuthFrontError as e:
            return self._error_page(e, outcome=f"authorize_{e.code}")

        nonce = secrets.token_urlsafe(16)
        txn = secrets.token_urlsafe(8)
        state = self.tokens.sign(
            {
                "n": nonce,
                "t": txn,
                "ch": hashlib.sha256(client.client_id.encode()).hexdigest(),
                "f": client.family.name,
                "ru": ru,
                "cs": q.get("state") or "",
                "nm": client.name[:64],
            },
            STATE_TTL_MS,
        )
        # The full client id must not ride in Cognito's 1,024-char ``state``; it comes
        # back at /token, where the wrapped code pins it by hash.
        cognito = f"https://{self.cfg.cognito_domain}/oauth2/authorize?" + urlencode(
            {
                "response_type": "code",
                "client_id": self.cfg.cognito_client_ids[client.family.name],
                "redirect_uri": self.cfg.callback,
                "scope": COGNITO_SCOPES,
                "code_challenge": q["code_challenge"],
                "code_challenge_method": "S256",
                "state": state,
            }
        )
        r = Response.redirect(cognito, outcome="to_cognito", family=client.family.name)
        r.cookies.append(
            f"{txn_cookie_name(txn)}={nonce}; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=600"
        )
        return r

    # --- callback (Cognito -> front) -----------------------------------------
    def callback(self, q: dict[str, str], cookies: Mapping[str, str] | None) -> Response:
        s = self.tokens.open_signed(q.get("state"))
        cookie_nonce = _nonce_for(cookies, s.get("t")) if s else None
        if not s or not cookie_nonce or not hmac.compare_digest(s["n"], cookie_nonce):
            return self._error_page(
                InvalidRequest("sign-in session expired or did not start here"),
                outcome="callback_bad_state",
            )
        fam = FAMILIES.get(s["f"])
        if not fam or not fam.allows_redirect(s["ru"]):
            return self._error_page(InvalidRedirect(), outcome="callback_bad_redirect")
        if q.get("error"):
            return self._to_client(
                s["ru"],
                {"error": q["error"]},
                s["cs"],
                txn=s["t"],
                outcome="cognito_error",
                family=fam.name,
            )
        code = q.get("code")
        if not code:
            return self._error_page(InvalidRequest("no code"), outcome="callback_no_code")
        csrf = self.tokens.sign({"n": s["n"], "t": s["t"]}, CONSENT_TTL_MS)
        held = self.tokens.wrap_code(
            {"c": code, "ch": s["ch"], "f": fam.name, "ru": s["ru"], "cs": s["cs"]},
            CONSENT_TTL_MS,
            context=self.tokens.HELD_CONTEXT,
        )
        return Response.page(
            200,
            self._consent_html(s["nm"], s["ru"], csrf, held),
            # The redirect URI was validated against the family at authorize and is
            # rechecked at consent; only its origin is added to form-action.
            form_action_origins=(_origin(s["ru"]),),
            outcome="consent_shown",
            family=fam.name,
        )

    def consent(self, form: dict[str, str], cookies: Mapping[str, str] | None) -> Response:
        csrf = self.tokens.open_signed(form.get("csrf"))
        held = self.tokens.unwrap_code(form.get("held"), context=self.tokens.HELD_CONTEXT)
        cookie_nonce = _nonce_for(cookies, csrf.get("t")) if csrf else None
        if (
            not csrf
            or not held
            or not cookie_nonce
            or not hmac.compare_digest(csrf["n"], cookie_nonce)
        ):
            return self._error_page(InvalidRequest("consent expired"), outcome="consent_bad_csrf")
        txn = csrf["t"]
        if form.get("decision") != "allow":
            return self._to_client(
                held["ru"],
                {"error": "access_denied"},
                held["cs"],
                txn=txn,
                outcome="denied",
                family=held["f"],
            )
        code = self.tokens.wrap_code(
            {"c": held["c"], "ch": held["ch"], "f": held["f"], "ru": held["ru"]}, CODE_TTL_MS
        )
        return self._to_client(
            held["ru"], {"code": code}, held["cs"], txn=txn, outcome="allowed", family=held["f"]
        )

    # --- token ---------------------------------------------------------------
    def token(self, form: dict[str, str]) -> Response:
        gt = form.get("grant_type")
        try:
            client = self.resolve_client(form.get("client_id"))
        except InvalidClient as e:
            return self._oauth_error(e, outcome="token_invalid_client")
        cid = self.cfg.cognito_client_ids[client.family.name]
        ch = hashlib.sha256(client.client_id.encode()).hexdigest()
        if gt == "authorization_code":
            w = self.tokens.unwrap_code(form.get("code"))
            if (
                not w
                or w["ch"] != ch
                or w["ru"] != form.get("redirect_uri")
                or w["f"] != client.family.name
            ):
                return self._oauth_error(
                    InvalidGrant(), outcome="token_bad_code", family=client.family.name
                )
            upstream = {
                "grant_type": "authorization_code",
                "client_id": cid,
                "code": w["c"],
                "redirect_uri": self.cfg.callback,
                "code_verifier": form.get("code_verifier") or "",
            }
        elif gt == "refresh_token":
            if not form.get("refresh_token"):
                return self._oauth_error(
                    InvalidGrant(), outcome="token_no_refresh", family=client.family.name
                )
            upstream = {
                "grant_type": "refresh_token",
                "client_id": cid,
                "refresh_token": form["refresh_token"],
            }
        else:
            return self._oauth_error(
                OAuthFrontError("unsupported_grant_type"),
                outcome="token_unsupported",
                family=client.family.name,
            )
        status, j = self.cognito.exchange(upstream)
        if status != 200 or "access_token" not in j:
            # PKCE mismatch comes back as invalid_request from Cognito; RFC 7636 says
            # invalid_grant. A dead refresh token is invalid_grant already. Nothing else of
            # Cognito's body is passed through.
            #
            # A refused refresh gets its own outcome: with rotation on, a well-behaved
            # client never presents a refresh token twice, so a rejected refresh is either a
            # revoked session (sign-out, then one stale retry) or a rotated token being
            # replayed by someone else. Cognito does not revoke the family on reuse (plan
            # A.3), so the alarm on this outcome is the detection.
            outcome = (
                "refresh_rejected"
                if gt == "refresh_token" and j.get("error") == "invalid_grant"
                else f"token_upstream_{j.get('error', status)}"
            )
            return self._oauth_error(InvalidGrant(), outcome=outcome, family=client.family.name)
        out = {
            "access_token": j["access_token"],
            "token_type": "Bearer",
            "expires_in": j.get("expires_in", 3600),
            "scope": metadata.SCOPE,
        }
        if j.get("refresh_token"):
            out["refresh_token"] = j["refresh_token"]
        return Response.json(200, out, outcome="ok", family=client.family.name)

    def revoke(self, form: dict[str, str]) -> Response:
        try:
            client = self.resolve_client(form.get("client_id"))
        except InvalidClient:
            return Response(200, outcome="revoke_unknown_client")  # RFC 7009: always 200
        if form.get("token"):
            self.cognito.revoke(form["token"], self.cfg.cognito_client_ids[client.family.name])
        return Response(200, outcome="ok", family=client.family.name)

    # --- helpers -------------------------------------------------------------
    def _to_client(
        self, ru: str, params: dict[str, str], client_state: str, *, txn: str, **kw: Any
    ) -> Response:
        # ``ru`` was validated against the family at authorize and callback; recheck anyway.
        fam = FAMILIES[kw["family"]]
        if not fam.allows_redirect(ru):
            return self._error_page(InvalidRedirect(), outcome="redirect_refused")
        sep = "&" if urlsplit(ru).query else "?"
        url = ru + sep + urlencode({**params, "state": client_state, "iss": self.cfg.base})
        r = Response.redirect(url, **kw)
        r.cookies.append(_clear_cookie(txn))
        return r

    @staticmethod
    def _oauth_error(e: OAuthFrontError, **kw: Any) -> Response:
        body = {"error": e.code}
        if e.safe_description:
            body["error_description"] = e.safe_description
        return Response.json(e.status, body, **kw)

    def _error_page(self, e: OAuthFrontError, **kw: Any) -> Response:
        return Response.page(
            400,
            "<!doctype html><meta charset=utf-8><title>Sign-in request rejected</title>"
            f"<h1>Sign-in request rejected</h1><p>{html.escape(e.code)}"
            + (f": {html.escape(e.safe_description)}" if e.safe_description else "")
            + f"</p><p>{html.escape(self.cfg.deployment_name)}</p>",
            **kw,
        )

    def _consent_html(self, name: str, ru: str, csrf: str, held: str) -> str:
        host = urlsplit(ru).hostname or ru
        loop = is_loopback_redirect(ru)
        e = html.escape
        warn = (
            "<p class=w><b>This is an app on this computer.</b> Only allow it if you just "
            "started this sign-in yourself.</p>"
            if loop
            else ""
        )
        return (
            "<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>Allow {e(name)}?</title>"
            "<style>body{font:16px system-ui;margin:3rem auto;max-width:34rem;padding:0 1rem}"
            ".w{background:#fff3cd;padding:.75rem;border-radius:.5rem}button{font:inherit;padding:.6rem 1.4rem;margin-right:.5rem}</style>"
            f"<h1>Allow {e(name)} to use {e(self.cfg.deployment_name)}?</h1>"
            "<p>It will act as the account you just signed in with, with that account's permissions.</p>"
            f"<p>It will return to: <b>{e(host)}</b></p>{warn}"
            "<form method=post action=/oauth/consent>"
            f"<input type=hidden name=csrf value='{e(csrf)}'><input type=hidden name=held value='{e(held)}'>"
            "<button name=decision value=allow>Allow</button><button name=decision value=deny>Deny</button></form>"
            "</html>"
        )
