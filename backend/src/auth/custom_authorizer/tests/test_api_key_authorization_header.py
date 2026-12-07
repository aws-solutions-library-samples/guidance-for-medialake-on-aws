"""The API key uses the required Authorization identity source exclusively.

``Authorization: ApiKey <key>`` reaches the REQUEST authorizer and is disjoint
from Bearer and SigV4. ``x-api-key`` is deliberately rejected—even alongside a
dummy Authorization value—so there is one credential, one precedence rule, and
no cache-key alias if authorizer caching is ever changed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHZ = Path(__file__).resolve().parents[1]
if str(_AUTHZ) not in sys.path:
    sys.path.insert(0, str(_AUTHZ))

from strategies.api_key_strategy import APIKeyStrategy, api_key_resource_allowed  # noqa: E402

KEY = "ml_live_abcdefghijklmnopqrstuvwxyz"


@pytest.fixture
def strategy():
    return APIKeyStrategy()


class TestExtractionFromAuthorization:
    def test_authorization_apikey_is_accepted(self, strategy):
        assert strategy.can_handle({"Authorization": f"ApiKey {KEY}"}) is True
        assert strategy._extract_api_key({"Authorization": f"ApiKey {KEY}"}) == KEY

    def test_the_scheme_is_case_insensitive(self, strategy):
        for scheme in ("ApiKey", "apikey", "APIKEY", "ApIkEy"):
            assert strategy._extract_api_key({"Authorization": f"{scheme} {KEY}"}) == KEY

    def test_x_api_key_is_not_an_alternate_credential(self, strategy):
        assert strategy.can_handle({"x-api-key": KEY}) is False
        assert strategy._extract_api_key({"x-api-key": KEY}) is None

    def test_x_api_key_cannot_override_or_alias_authorization(self, strategy):
        headers = {"Authorization": f"ApiKey {KEY}", "x-api-key": "ml_live_other"}
        assert strategy._extract_api_key(headers) == KEY

    def test_header_lookup_is_case_insensitive(self, strategy):
        assert strategy._extract_api_key({"authorization": f"ApiKey {KEY}"}) == KEY

    def test_surrounding_whitespace_is_trimmed(self, strategy):
        assert strategy._extract_api_key({"Authorization": f"ApiKey   {KEY}  "}) == KEY

    def test_a_key_containing_spaces_is_not_truncated(self, strategy):
        """Split on the FIRST space only — the remainder is the key verbatim."""
        odd = "ml_live_has space"
        assert strategy._extract_api_key({"Authorization": f"ApiKey {odd}"}) == odd

    def test_no_key_anywhere_is_not_handled(self, strategy):
        assert strategy.can_handle({}) is False
        assert strategy.can_handle({"Authorization": "ApiKey"}) is False
        assert strategy._extract_api_key({}) is None


class TestAllowedResources:
    def test_empty_resources_means_no_additional_narrowing(self):
        assert api_key_resource_allowed("assets/a-1", []) is True

    def test_exact_resource_matches_only_itself(self):
        scopes = ["assets/a-1"]
        assert api_key_resource_allowed("assets/a-1", scopes) is True
        assert api_key_resource_allowed("assets/a-2", scopes) is False

    def test_wildcard_covers_nested_resource_paths(self):
        scopes = ["assets/*"]
        assert api_key_resource_allowed("assets/a-1", scopes) is True
        assert api_key_resource_allowed("assets/a-1/representations/r-1", scopes) is True
        assert api_key_resource_allowed("teams/t-1", scopes) is False

    def test_non_star_regex_characters_are_literal(self):
        scopes = ["assets/[special]"]
        assert api_key_resource_allowed("assets/[special]", scopes) is True
        assert api_key_resource_allowed("assets/s", scopes) is False

    def test_configured_resources_fail_closed_on_empty_path(self):
        assert api_key_resource_allowed("", ["*"]) is False


class TestSchemesAreDisjoint:
    """A single Authorization header must match exactly one strategy.

    The handler picks the FIRST strategy whose can_handle returns True, in the order
    JWT, IAM, APIKey. If two ever matched the same header, requests would silently
    authenticate through the wrong one.
    """

    def test_api_key_does_not_claim_a_bearer_token(self, strategy):
        assert strategy.can_handle({"Authorization": "Bearer some.jwt.token"}) is False

    def test_api_key_does_not_claim_a_sigv4_header(self, strategy):
        sigv4 = "AWS4-HMAC-SHA256 Credential=AKIA/20260815/us-east-1/execute-api/aws4_request"
        assert strategy.can_handle({"Authorization": sigv4}) is False

    def test_iam_does_not_claim_an_apikey_header(self):
        from strategies.iam_strategy import IAMStrategy

        assert IAMStrategy().can_handle({"Authorization": f"ApiKey {KEY}"}) is False

    def test_only_one_strategy_claims_each_scheme(self, strategy):
        """Walk the real header shapes and assert exactly one claimant each.

        JWTStrategy is excluded from instantiation because it needs PyJWT, which is
        in the authorizer's own bundle and not the backend venv; its can_handle is a
        pure Bearer check, asserted directly below instead.
        """
        from strategies.iam_strategy import IAMStrategy

        iam = IAMStrategy()
        cases = {
            "Bearer a.b.c": ("jwt",),
            "AWS4-HMAC-SHA256 Credential=x": ("iam",),
            f"ApiKey {KEY}": ("api_key",),
        }
        for header, expected in cases.items():
            claimed = []
            # JWT: replicate its check (bearer, exactly two parts).
            parts = header.split()
            if len(parts) == 2 and parts[0].lower() == "bearer":
                claimed.append("jwt")
            if iam.can_handle({"Authorization": header}):
                claimed.append("iam")
            if strategy.can_handle({"Authorization": header}):
                claimed.append("api_key")
            assert tuple(claimed) == expected, f"{header!r} claimed by {claimed}"
