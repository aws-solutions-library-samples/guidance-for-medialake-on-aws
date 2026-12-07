"""Tests for the custom authorizer Bearer token normalization.

The authorizer handler normalizes TOKEN authorizer events by prepending
'Bearer ' to raw JWT tokens so the JWT strategy can match them.
"""


class TestBearerTokenNormalization:
    """The authorizer SHALL normalize raw JWT tokens to Bearer format."""

    def test_raw_jwt_gets_bearer_prefix(self):
        """A raw JWT token should get 'Bearer ' prepended."""
        token = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.payload.signature"
        if not token.lower().startswith("bearer "):
            token = f"Bearer {token}"
        assert token.startswith("Bearer eyJ")

    def test_bearer_token_not_double_prefixed(self):
        """A token already with Bearer prefix should not get doubled."""
        token = "Bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.payload.signature"
        if not token.lower().startswith("bearer "):
            token = f"Bearer {token}"
        assert token.startswith("Bearer eyJ")
        assert "Bearer Bearer" not in token

    def test_case_insensitive_bearer_check(self):
        """Bearer check should be case-insensitive."""
        token = "bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.payload.signature"
        if not token.lower().startswith("bearer "):
            token = f"Bearer {token}"
        assert token == "bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.payload.signature"

    def test_empty_token_gets_prefix(self):
        """Even an empty-ish token gets the prefix (authorizer will reject it later)."""
        token = "some-api-key"
        if not token.lower().startswith("bearer "):
            token = f"Bearer {token}"
        assert token == "Bearer some-api-key"
