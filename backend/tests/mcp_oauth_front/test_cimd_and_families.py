"""CIMD document validation and the per-family redirect policy."""

from __future__ import annotations

import json

import pytest

from mcp_oauth_front.domain.cimd import validate_cimd
from mcp_oauth_front.domain.families import (
    CLAUDE_CIMD,
    CLAUDE_CODE_CIMD,
    FAMILIES,
    dcr_family_for_redirects,
    family_for_cimd,
    is_loopback_redirect,
    loopback_matches_registered,
)

URL = CLAUDE_CODE_CIMD


def _doc(**over):
    d = {
        "client_id": URL,
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
        "token_endpoint_auth_method": "none",
    }
    d.update(over)
    return json.dumps(d).encode()


def test_valid_document():
    m = validate_cimd(URL, _doc())
    assert m.client_name == "Claude Code" and len(m.redirect_uris) == 2


def test_chatgpt_style_methods_list_is_accepted():
    m = validate_cimd(
        URL,
        _doc(
            token_endpoint_auth_method="private_key_jwt",
            token_endpoint_auth_methods_supported=["none", "private_key_jwt"],
        ),
    )
    assert m.client_id == URL


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (_doc(client_id="https://claude.ai/oauth/other"), "client_id"),
        (_doc(redirect_uris=[]), "redirect_uris"),
        (_doc(token_endpoint_auth_method="client_secret_basic"), "public"),
        (b"not json", "json"),
        (b"[]", "object"),
        (b"x" * 70000, "large"),
    ],
)
def test_invalid_documents(raw, reason):
    with pytest.raises(ValueError, match=reason):
        validate_cimd(URL, raw)


def test_pinned_documents_shipped_with_the_code_validate():
    import pathlib

    d = (
        pathlib.Path(__file__).resolve().parents[2]
        / "src"
        / "mcp_oauth_front"
        / "infra"
        / "pinned_cimd"
    )
    files = list(d.glob("*.json"))
    assert files, "pinned CIMD copies missing"
    for f in files:
        raw = f.read_bytes()
        validate_cimd(json.loads(raw)["client_id"], raw)


@pytest.mark.parametrize(
    ("uri", "ok"),
    [
        ("http://127.0.0.1:48123/callback", True),
        ("http://localhost:1/callback", True),
        ("http://localhost/callback", True),
        ("https://127.0.0.1:5/callback", False),
        ("http://127.0.0.1:5/other", False),
        ("http://localhost.evil.example/callback", False),
        ("http://user@127.0.0.1:5/callback", False),
        ("http://127.0.0.1:5/callback?x=1", False),
        ("http://127.0.0.1:5/callback#f", False),
        ("http://[::1]:5/callback", False),
        ("not a url", False),
    ],
)
def test_loopback_policy(uri, ok):
    assert is_loopback_redirect(uri) is ok


def test_portless_registration_matches_any_port():
    assert loopback_matches_registered(
        "http://localhost/callback", "http://localhost:51695/callback"
    )
    assert loopback_matches_registered("http://127.0.0.1/callback", "http://127.0.0.1:1/callback")
    assert not loopback_matches_registered(
        "http://localhost/callback", "http://127.0.0.1:1/callback"
    )
    assert not loopback_matches_registered(
        "http://localhost:3118/callback", "http://localhost:4/callback"
    )
    assert loopback_matches_registered(
        "https://claude.ai/api/mcp/auth_callback", "https://claude.ai/api/mcp/auth_callback"
    )


def test_family_lookup_respects_enabled_set():
    assert family_for_cimd(CLAUDE_CIMD, frozenset({"claude"})).name == "claude"
    assert family_for_cimd(CLAUDE_CIMD, frozenset({"claude-code"})) is None
    assert (
        family_for_cimd(
            "https://chatgpt.com/oauth/abc_123/client.json", frozenset({"chatgpt"})
        ).name
        == "chatgpt"
    )
    assert (
        family_for_cimd("https://chatgpt.com/oauth/../client.json", frozenset({"chatgpt"})) is None
    )


def test_hosted_families_never_allow_loopback():
    for name in ("claude", "chatgpt", "quick"):
        assert not FAMILIES[name].allows_redirect("http://127.0.0.1:5/callback"), name


def test_dcr_family_requires_every_redirect_to_match():
    q = "https://eu-west-1.quicksight.aws.amazon.com/sn/oauthcallback"
    assert dcr_family_for_redirects([q], frozenset({"quick"})).name == "quick"
    assert dcr_family_for_redirects([q, "https://evil.example/"], frozenset({"quick"})) is None
    assert dcr_family_for_redirects([q], frozenset({"claude"})) is None
    assert dcr_family_for_redirects([], frozenset({"quick"})) is None


def test_redirect_patterns_reject_trailing_characters():
    """``$`` matches before a trailing newline, so ``re.match`` with ``$`` would have let
    ``...oauthcallback\\n`` register and then be written into a Location header."""
    q = "https://eu-west-1.quicksight.aws.amazon.com/sn/oauthcallback"
    assert FAMILIES["quick"].allows_redirect(q)
    for bad in (q + "\n", q + "\n/x", q + "?x=1", q + "/", " " + q):
        assert not FAMILIES["quick"].allows_redirect(bad), repr(bad)
    chat = "https://chatgpt.com/connector/oauth/abc_123"
    assert FAMILIES["chatgpt"].allows_redirect(chat)
    assert not FAMILIES["chatgpt"].allows_redirect(chat + "\n")
    assert FAMILIES["chatgpt"].identifies("https://chatgpt.com/oauth/abc/client.json")
    assert not FAMILIES["chatgpt"].identifies("https://chatgpt.com/oauth/abc/client.json\n")


def test_quick_identifies_with_its_per_account_cimd():
    """Quick sends a CIMD URL on its regional host, one per Quick account."""
    url = "https://us-east-1.quicksight.aws.amazon.com/account/EXAMPLEquickAccountId0000000000000000000000/oauth/client"
    assert family_for_cimd(url, frozenset({"quick"})).name == "quick"
    assert family_for_cimd(url, frozenset({"claude"})) is None
    for bad in (
        url + "/x",
        url + "\n",
        url.replace("quicksight.aws.amazon.com", "quicksight.aws.amazon.com.evil.example"),
        "https://us-east-1.quicksight.aws.amazon.com/account/../oauth/client",
        "http://us-east-1.quicksight.aws.amazon.com/account/abc/oauth/client",
    ):
        assert family_for_cimd(bad, frozenset({"quick"})) is None, bad
