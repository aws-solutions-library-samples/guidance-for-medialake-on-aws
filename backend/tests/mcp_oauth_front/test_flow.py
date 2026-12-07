"""The OAuth front's flow: happy paths, every abuse case from the plan, and token semantics."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest

from mcp_oauth_front.domain.families import CLAUDE_CIMD, CLAUDE_CODE_CIMD
from mcp_oauth_front.domain.flow import TXN_COOKIE_PREFIX, Flow

from .conftest import HOST

LOOPBACK = "http://127.0.0.1:48123/callback"
CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback"


def _pkce() -> tuple[str, str]:
    v = secrets.token_urlsafe(48)
    c = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    return v, c


def _authorize_params(client_id=CLAUDE_CODE_CIMD, redirect=LOOPBACK, challenge="x" * 43, **extra):
    p = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "client-state-1",
        "resource": f"https://{HOST}/mcp",
    }
    p.update(extra)
    return p


def _cookie_nonce(r) -> dict[str, str]:
    """The browser's cookie jar after ``authorize``: the one per-transaction cookie it set."""
    m = re.match(
        rf"({re.escape(TXN_COOKIE_PREFIX)}[A-Za-z0-9_-]+)=([^;]+); Secure; HttpOnly; SameSite=Lax; Path=/",
        r.cookies[0],
    )
    assert m, r.cookies
    return {m.group(1): m.group(2)}


def _consent_form(page_html: str) -> dict[str, str]:
    fields = dict(re.findall(r"name=(csrf|held) value='([^']+)'", page_html))
    assert set(fields) == {"csrf", "held"}
    import html

    return {k: html.unescape(v) for k, v in fields.items()}


def _run_browser(flow: Flow, cognito, params: dict, decision="allow"):
    """Authorize → (Cognito issues a code) → callback → consent. Returns the final redirect."""
    r = flow.authorize(params)
    assert r.status == 302, (r.status, r.body[:200])
    nonce = _cookie_nonce(r)
    cog = urlsplit(r.headers["location"])
    cq = {k: v[0] for k, v in parse_qs(cog.query).items()}
    assert cog.netloc.endswith(".amazoncognito.com") and cog.path == "/oauth2/authorize"
    assert cq["code_challenge"] == params["code_challenge"]  # the client's own PKCE goes through
    assert cq["redirect_uri"].endswith("/oauth/callback")
    assert len(cq["state"]) <= 1024
    code = cognito.issue_code(params.get("_verifier", ""))
    cb = flow.callback({"code": code, "state": cq["state"]}, nonce)
    assert cb.status == 200 and "<form" in cb.body, cb.body[:200]
    form = _consent_form(cb.body)
    form["decision"] = decision
    return flow.consent(form, nonce), cq


def _final_params(r) -> dict[str, str]:
    assert r.status == 302
    return {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}


# --- discovery ---------------------------------------------------------------


def test_metadata_documents(flow):
    prm = json.loads(flow.protected_resource().body)
    asm = json.loads(flow.authorization_server().body)
    assert prm["resource"] == f"https://{HOST}/mcp"
    assert prm["authorization_servers"] == [asm["issuer"] == f"https://{HOST}" and asm["issuer"]]
    assert asm["code_challenge_methods_supported"] == ["S256"]
    assert asm["client_id_metadata_document_supported"] is True
    assert asm["token_endpoint_auth_methods_supported"] == ["none"]
    assert asm["authorization_response_iss_parameter_supported"] is True
    assert "openid" not in asm["scopes_supported"]


# --- the happy paths -----------------------------------------------------------


def test_claude_code_cimd_end_to_end(flow, cognito, cimd):
    v, c = _pkce()
    final, _ = _run_browser(flow, cognito, _authorize_params(challenge=c, _verifier=v))
    p = _final_params(final)
    assert set(p) == {"code", "state", "iss"}
    assert p["state"] == "client-state-1" and p["iss"] == f"https://{HOST}"
    assert final.cookies and "Max-Age=0" in final.cookies[0]
    assert cimd.calls == [CLAUDE_CODE_CIMD]

    t = flow.token(
        {
            "grant_type": "authorization_code",
            "client_id": CLAUDE_CODE_CIMD,
            "redirect_uri": LOOPBACK,
            "code": p["code"],
            "code_verifier": v,
        }
    )
    body = json.loads(t.body)
    assert t.status == 200
    assert set(body) == {"access_token", "token_type", "expires_in", "scope", "refresh_token"}
    assert "id_token" not in body
    up = cognito.exchanges[-1]
    assert (
        up["client_id"] == "cog-claude-code"
        and up["redirect_uri"] == f"https://{HOST}/oauth/callback"
    )
    assert up["code_verifier"] == v


def test_claude_desktop_hosted_callback(flow, cognito):
    v, c = _pkce()
    final, _ = _run_browser(
        flow, cognito, _authorize_params(CLAUDE_CIMD, CLAUDE_CB, c, _verifier=v)
    )
    assert _final_params(final)["code"]
    assert final.headers["location"].startswith(CLAUDE_CB + "?")


def test_dcr_quick_end_to_end(flow, cognito):
    quick_cb = "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"
    reg = flow.register({"redirect_uris": [quick_cb], "client_name": "Amazon Quick"})
    assert reg.status == 201
    cid = json.loads(reg.body)["client_id"]
    assert cid.startswith("dcr.") and "client_secret" not in reg.body
    v, c = _pkce()
    final, _ = _run_browser(flow, cognito, _authorize_params(cid, quick_cb, c, _verifier=v))
    p = _final_params(final)
    t = flow.token(
        {
            "grant_type": "authorization_code",
            "client_id": cid,
            "redirect_uri": quick_cb,
            "code": p["code"],
            "code_verifier": v,
        }
    )
    assert t.status == 200 and cognito.exchanges[-1]["client_id"] == "cog-quick"


def test_quick_cimd_end_to_end(flow, cognito, cimd):
    """Quick identifies with its per-account CIMD at /oauth/authorize, with no DCR call
    (seen live 2026-11-09: \"invalid_client: unknown client\" before the family accepted it)."""
    from .conftest import QUICK_CIMD

    quick_cb = "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"
    v, c = _pkce()
    final, _ = _run_browser(flow, cognito, _authorize_params(QUICK_CIMD, quick_cb, c, _verifier=v))
    p = _final_params(final)
    assert final.headers["location"].startswith(quick_cb + "?") and cimd.calls == [QUICK_CIMD]
    t = flow.token(
        {
            "grant_type": "authorization_code",
            "client_id": QUICK_CIMD,
            "redirect_uri": quick_cb,
            "code": p["code"],
            "code_verifier": v,
        }
    )
    assert t.status == 200 and cognito.exchanges[-1]["client_id"] == "cog-quick"


def test_quick_cimd_cannot_use_a_redirect_outside_the_family(flow, cimd):
    """A staging callback is in Quick's document but not in the family's allowlist."""
    from .conftest import QUICK_CIMD

    _, c = _pkce()
    staging = "https://staging.quicksight.example/sn/oauthcallback"
    r = flow.authorize(_authorize_params(QUICK_CIMD, staging, c))
    assert r.status == 400 and "location" not in {k.lower() for k in r.headers}


def test_refresh_passes_rotation_through(flow, cognito):
    cognito.refresh_tokens.add("rt-old")
    t = flow.token(
        {"grant_type": "refresh_token", "client_id": CLAUDE_CODE_CIMD, "refresh_token": "rt-old"}
    )
    body = json.loads(t.body)
    assert t.status == 200 and body["refresh_token"] != "rt-old" and "id_token" not in body
    again = flow.token(
        {"grant_type": "refresh_token", "client_id": CLAUDE_CODE_CIMD, "refresh_token": "rt-old"}
    )
    assert again.status == 400 and json.loads(again.body)["error"] == "invalid_grant"


def test_deny_returns_access_denied_with_iss(flow, cognito):
    v, c = _pkce()
    final, _ = _run_browser(
        flow, cognito, _authorize_params(challenge=c, _verifier=v), decision="deny"
    )
    p = _final_params(final)
    assert p == {"error": "access_denied", "state": "client-state-1", "iss": f"https://{HOST}"}


def test_cognito_error_is_relayed_with_iss(flow, cognito):
    r = flow.authorize(_authorize_params())
    nonce = _cookie_nonce(r)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    cb = flow.callback({"error": "access_denied", "state": state}, nonce)
    assert _final_params(cb) == {
        "error": "access_denied",
        "state": "client-state-1",
        "iss": f"https://{HOST}",
    }


def test_revoke_always_200(flow, cognito):
    assert flow.revoke({"client_id": CLAUDE_CODE_CIMD, "token": "rt-x"}).status == 200
    assert cognito.revoked == [("rt-x", "cog-claude-code")]
    assert flow.revoke({"client_id": "https://evil.example/x", "token": "rt-x"}).status == 200
    assert len(cognito.revoked) == 1


# --- authorize abuse: every case is a page with no Location ---------------------


@pytest.mark.parametrize(
    "override",
    [
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": CLAUDE_CB},  # hosted callback with Claude Code's identity
        {"client_id": CLAUDE_CIMD},  # Claude Desktop's identity with a loopback
        {"redirect_uri": "http://localhost.evil.example/callback"},
        {"redirect_uri": "http://evil@127.0.0.1:5555/callback"},
        {"redirect_uri": "http://127.0.0.1:5555/steal"},
        {"redirect_uri": "http://127.0.0.1:5555/callback#frag"},
        {"redirect_uri": "https://127.0.0.1:5555/callback"},
        {"code_challenge_method": "plain"},
        {"code_challenge": ""},
        {"response_type": "token"},
        {"client_id": "https://evil.example/client.json"},
        {"client_id": "dcr.eyJmIjoicXVpY2sifQ.AAAA"},
        {"resource": "https://other.example/mcp"},
        {"client_id": "https://chatgpt.com/oauth/client.json"},  # family not enabled in tests
    ],
)
def test_authorize_refuses_without_redirecting(flow, override):
    r = flow.authorize(_authorize_params(**override))
    assert r.status == 400
    assert "location" not in r.headers
    assert r.headers["content-type"].startswith("text/html")
    assert not r.cookies


def test_authorize_accepts_any_loopback_port_for_claude_code(flow):
    for ru in (
        "http://localhost:1/callback",
        "http://127.0.0.1:65535/callback",
        "http://localhost/callback",
    ):
        assert flow.authorize(_authorize_params(redirect=ru)).status == 302, ru


# --- register abuse ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"redirect_uris": ["https://evil.example/cb"]}, "invalid_redirect_uri"),
        (
            {
                "redirect_uris": [
                    "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback",
                    "https://evil.example/cb",
                ]
            },
            "invalid_redirect_uri",
        ),
        ({"redirect_uris": []}, "invalid_redirect_uri"),
        (
            {"redirect_uris": ["http://127.0.0.1/callback"]},
            "invalid_redirect_uri",
        ),  # no DCR family allows loopback
        (
            {
                "redirect_uris": ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"],
                "token_endpoint_auth_method": "client_secret_basic",
            },
            "invalid_client_metadata",
        ),
    ],
)
def test_register_refuses(flow, body, error):
    r = flow.register(body)
    assert r.status == 400 and json.loads(r.body)["error"] == error


def test_dcr_id_cannot_be_edited(flow):
    reg = flow.register(
        {"redirect_uris": ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]}
    )
    cid = json.loads(reg.body)["client_id"]
    payload, mac = cid[4:].split(".")
    forged = "dcr." + payload[:-2] + ("AA" if not payload.endswith("AA") else "BB") + "." + mac
    assert (
        flow.authorize(
            _authorize_params(
                forged, "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"
            )
        ).status
        == 400
    )


# --- callback / consent abuse --------------------------------------------------------


def test_callback_without_the_browser_cookie_is_refused(flow, cognito):
    r = flow.authorize(_authorize_params())
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    jar = _cookie_nonce(r)
    (name,) = jar
    for cookies in (None, {}, {name: "other-browser"}, {TXN_COOKIE_PREFIX + "zzzzzzzz": jar[name]}):
        cb = flow.callback({"code": "c", "state": state}, cookies)
        assert cb.status == 400 and "location" not in cb.headers


def test_two_sign_ins_in_one_browser_do_not_collide(flow, cognito):
    """Claude Desktop and Claude Code connecting within ten minutes of each other share a
    browser. Each sign-in has its own cookie, so the first still completes after the
    second has started, and each clears only its own cookie on the way out."""
    v1, c1 = _pkce()
    v2, c2 = _pkce()
    r1 = flow.authorize(_authorize_params(challenge=c1, _verifier=v1))
    r2 = flow.authorize(_authorize_params(CLAUDE_CIMD, CLAUDE_CB, c2, _verifier=v2))
    jar = {**_cookie_nonce(r1), **_cookie_nonce(r2)}
    assert len(jar) == 2, "one cookie per transaction"
    s1 = parse_qs(urlsplit(r1.headers["location"]).query)["state"][0]
    cb1 = flow.callback({"code": cognito.issue_code(v1), "state": s1}, jar)
    assert cb1.status == 200 and "<form" in cb1.body
    form = _consent_form(cb1.body)
    form["decision"] = "allow"
    final = flow.consent(form, jar)
    assert final.status == 302 and "code=" in final.headers["location"]
    (cleared,) = final.cookies
    (name1,) = _cookie_nonce(r1)
    assert cleared.startswith(f"{name1}=;") and "Max-Age=0" in cleared
    # The second sign-in is untouched and completes on its own cookie.
    s2 = parse_qs(urlsplit(r2.headers["location"]).query)["state"][0]
    cb2 = flow.callback({"code": cognito.issue_code(v2), "state": s2}, jar)
    assert cb2.status == 200 and "Claude" in cb2.body


def test_callback_with_tampered_state_is_refused(flow):
    r = flow.authorize(_authorize_params())
    nonce = _cookie_nonce(r)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    p, m = state.split(".")
    bad = p[:-1] + ("A" if p[-1] != "A" else "B") + "." + m
    assert flow.callback({"code": "c", "state": bad}, nonce).status == 400


def test_consent_rejects_a_replayed_or_foreign_form(flow, cognito):
    r = flow.authorize(_authorize_params())
    nonce = _cookie_nonce(r)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    cb = flow.callback({"code": cognito.issue_code("v"), "state": state}, nonce)
    form = _consent_form(cb.body) | {"decision": "allow"}
    assert flow.consent(form, dict.fromkeys(nonce, "other-browser")).status == 400
    assert flow.consent({**form, "csrf": form["csrf"][:-2] + "AA"}, nonce).status == 400
    assert flow.consent({**form, "held": "AAAA"}, nonce).status == 400


def test_consent_page_names_the_client_and_redirect_host(flow, cognito):
    r = flow.authorize(_authorize_params())
    nonce = _cookie_nonce(r)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    cb = flow.callback({"code": cognito.issue_code("v"), "state": state}, nonce)
    assert (
        "Claude Code" in cb.body
        and "<b>127.0.0.1</b>" in cb.body
        and "app on this computer" in cb.body
    )
    assert "Example News Media Lake" in cb.body
    assert "cog-code" not in cb.body  # the Cognito code is never in clear
    csp = cb.headers["content-security-policy"]
    assert cb.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in csp
    # Chromium applies form-action to the redirect target of the consent POST, so the
    # validated redirect origin must be listed or Allow does nothing (seen live).
    assert "form-action 'self' http://127.0.0.1:48123;" in csp
    # Error pages carry no form and no extra origin.
    err = flow.authorize({**_authorize_params(), "redirect_uri": "https://evil.example/"})
    assert "form-action 'self';" in err.headers["content-security-policy"]


# --- token abuse --------------------------------------------------------------------


def _code_for(flow, cognito, client_id=CLAUDE_CODE_CIMD, redirect=LOOPBACK):
    v, c = _pkce()
    final, _ = _run_browser(flow, cognito, _authorize_params(client_id, redirect, c, _verifier=v))
    return _final_params(final)["code"], v


def _tok(flow, **o):
    base = {
        "grant_type": "authorization_code",
        "client_id": CLAUDE_CODE_CIMD,
        "redirect_uri": LOOPBACK,
    }
    r = flow.token({**base, **o})
    return r.status, json.loads(r.body).get("error")


def test_token_binds_code_to_client_redirect_and_verifier(flow, cognito):
    code, v = _code_for(flow, cognito)
    assert _tok(flow, code=code, code_verifier="wrong") == (
        400,
        "invalid_grant",
    )  # PKCE mismatch mapped
    code, v = _code_for(flow, cognito)
    assert _tok(flow, code=code, code_verifier=v, client_id=CLAUDE_CIMD) == (400, "invalid_grant")
    assert _tok(flow, code=code, code_verifier=v, redirect_uri="http://127.0.0.1:9/callback") == (
        400,
        "invalid_grant",
    )
    assert _tok(flow, code=code, code_verifier=v)[0] == 200
    assert _tok(flow, code=code, code_verifier=v) == (
        400,
        "invalid_grant",
    )  # replay: Cognito code is spent
    assert _tok(flow, code=code[:-3] + "AAA", code_verifier=v) == (400, "invalid_grant")
    assert _tok(flow, code="", code_verifier=v) == (400, "invalid_grant")


def test_token_other_errors(flow):
    assert _tok(flow, client_id="https://evil.example/x", code="c") == (401, "invalid_client")
    assert _tok(flow, grant_type="client_credentials") == (400, "unsupported_grant_type")
    assert _tok(flow, grant_type="refresh_token", refresh_token="nope") == (400, "invalid_grant")
    assert _tok(flow, grant_type="refresh_token") == (400, "invalid_grant")


def test_upstream_outage_is_not_passed_through(flow, cognito, monkeypatch):
    monkeypatch.setattr(
        cognito,
        "exchange",
        lambda form: (503, {"error": "upstream_unavailable", "message": "secret-ish"}),
    )
    cognito.refresh_tokens.add("rt")
    r = flow.token(
        {"grant_type": "refresh_token", "client_id": CLAUDE_CODE_CIMD, "refresh_token": "rt"}
    )
    assert r.status == 400 and "secret-ish" not in r.body


# --- codes and state expire ---------------------------------------------------------


def test_wrapped_code_expires(flow, cognito, monkeypatch):
    import time

    import mcp_oauth_front.domain.tokens as t

    code, v = _code_for(flow, cognito)
    real = time.time()
    monkeypatch.setattr(
        t, "now_ms", lambda: int((real + 120) * 1000)
    )  # 2 min later; codes live 60 s
    assert _tok(flow, code=code, code_verifier=v) == (400, "invalid_grant")


def test_state_expires(flow, cognito, monkeypatch):
    import time

    import mcp_oauth_front.domain.tokens as t

    r = flow.authorize(_authorize_params())
    nonce = _cookie_nonce(r)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    real = time.time()
    monkeypatch.setattr(t, "now_ms", lambda: int((real + 11 * 60) * 1000))  # state lives 10 min
    assert flow.callback({"code": "c", "state": state}, nonce).status == 400


def test_no_secret_material_in_outcomes(flow, cognito):
    """What the handler logs is only ``outcome`` and ``family``; neither may carry a value."""
    code, v = _code_for(flow, cognito)
    r = flow.token(
        {
            "grant_type": "authorization_code",
            "client_id": CLAUDE_CODE_CIMD,
            "redirect_uri": LOOPBACK,
            "code": code,
            "code_verifier": v,
        }
    )
    for field in (r.outcome, r.family):
        assert code not in field and v not in field and "at-" not in field


def test_cognito_callback_can_live_on_the_front_api_host(tokens, cimd, cognito):
    """The public host is the UI domain; Cognito returns the browser to the API host."""
    from mcp_oauth_front.domain.flow import FrontConfig

    from .conftest import CLIENT_IDS, COGNITO_DOMAIN

    cfg = FrontConfig(
        HOST,
        COGNITO_DOMAIN,
        CLIENT_IDS,
        frozenset({"claude-code"}),
        callback_host="abc.execute-api.us-east-1.amazonaws.com",
    )
    f = Flow(cfg, tokens, cimd, cognito)
    v, c = _pkce()
    r = f.authorize(_authorize_params(challenge=c))
    cq = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    assert cq["redirect_uri"] == "https://abc.execute-api.us-east-1.amazonaws.com/oauth/callback"
    assert json.loads(f.authorization_server().body)["issuer"] == f"https://{HOST}"
    final, _ = _run_browser(f, cognito, _authorize_params(challenge=c, _verifier=v))
    code = _final_params(final)["code"]
    t = f.token(
        {
            "grant_type": "authorization_code",
            "client_id": CLAUDE_CODE_CIMD,
            "redirect_uri": LOOPBACK,
            "code": code,
            "code_verifier": v,
        }
    )
    assert (
        t.status == 200
        and cognito.exchanges[-1]["redirect_uri"]
        == "https://abc.execute-api.us-east-1.amazonaws.com/oauth/callback"
    )


def test_a_refused_refresh_has_its_own_outcome(flow, cognito):
    """The refresh-reuse alarm counts ``refresh_rejected``; a refused code exchange
    must not inflate it."""
    cognito.refresh_tokens.add("rt-once")
    first = flow.token(
        {"grant_type": "refresh_token", "client_id": CLAUDE_CODE_CIMD, "refresh_token": "rt-once"}
    )
    assert first.status == 200
    replay = flow.token(
        {"grant_type": "refresh_token", "client_id": CLAUDE_CODE_CIMD, "refresh_token": "rt-once"}
    )
    assert (
        replay.status == 400
        and replay.outcome == "refresh_rejected"
        and replay.family == "claude-code"
    )
    bad_code = flow.token(
        {
            "grant_type": "authorization_code",
            "client_id": CLAUDE_CODE_CIMD,
            "code": "nope",
            "code_verifier": "v",
        }
    )
    assert bad_code.status == 400 and bad_code.outcome != "refresh_rejected"


def test_the_held_consent_value_is_not_a_code(flow, cognito):
    """The consent form carries the Cognito code sealed for the consent step. Pasting
    that value into ``/token`` must not redeem it: consent is the step that mints the
    client's code, so the two are sealed under different KMS encryption contexts."""
    v, c = _pkce()
    params = _authorize_params(challenge=c, _verifier=v)
    r = flow.authorize(params)
    nonce = _cookie_nonce(r)
    cq = {k: val[0] for k, val in parse_qs(urlsplit(r.headers["location"]).query).items()}
    cb = flow.callback({"code": cognito.issue_code(v), "state": cq["state"]}, nonce)
    held = _consent_form(cb.body)["held"]
    t = flow.token(
        {
            "grant_type": "authorization_code",
            "client_id": CLAUDE_CODE_CIMD,
            "redirect_uri": LOOPBACK,
            "code": held,
            "code_verifier": v,
        }
    )
    assert t.status == 400 and json.loads(t.body)["error"] == "invalid_grant"
    assert not cognito.exchanges, "nothing may reach Cognito without consent"
    # And a real code is not accepted where the held value belongs.
    form = _consent_form(cb.body)
    form["decision"] = "allow"
    final = flow.consent(form, nonce)
    code = _final_params(final)["code"]
    bad = flow.consent({"csrf": form["csrf"], "held": code, "decision": "allow"}, nonce)
    assert bad.status == 400 and bad.outcome == "consent_bad_csrf"
