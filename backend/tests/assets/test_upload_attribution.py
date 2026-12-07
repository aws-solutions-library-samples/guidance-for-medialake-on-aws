"""Tests for upload-provenance attribution in the registration mint path.

A connector-worker registration of an uploaded object carries the
``medialake-uploaded-by`` object tag; the mint must attribute CREATED_BY to that
user, not the worker's service principal. Absent tag → caller principal,
exactly as before.
"""

from __future__ import annotations

from types import SimpleNamespace

from api.routes.create_asset import _attributed_user


def _req(object_tags=None):
    return SimpleNamespace(object_tags=object_tags or {})


# A SERVICE principal (the connector worker / uploads service over IAM) — the
# only caller class allowed to re-attribute a mint via the tag.
CTX = SimpleNamespace(user_id="connector-worker", tenant_id="t-1", is_service=True)
# A human JWT caller must NEVER be able to attribute a mint to someone else.
HUMAN_CTX = SimpleNamespace(user_id="human-1", tenant_id="t-1", is_service=False)


class TestAttributedUser:
    def test_uploaded_by_tag_wins(self):
        req = _req({"medialake-uploaded-by": "user-42", "medialake-upload-session": "up-1"})
        assert _attributed_user(CTX, req) == "user-42"

    def test_absent_tag_keeps_caller_principal(self):
        assert _attributed_user(CTX, _req({})) == "connector-worker"
        assert _attributed_user(CTX, _req(None)) == "connector-worker"

    def test_blank_tag_keeps_caller_principal(self):
        assert _attributed_user(CTX, _req({"medialake-uploaded-by": "  "})) == "connector-worker"

    def test_non_string_tag_ignored(self):
        assert _attributed_user(CTX, _req({"medialake-uploaded-by": 42})) == "connector-worker"

    def test_tag_is_trimmed(self):
        assert _attributed_user(CTX, _req({"medialake-uploaded-by": " user-9 "})) == "user-9"

    def test_human_caller_cannot_reattribute(self):
        """Trust gate (CodeRabbit): the tag is honored only for service principals."""
        req = _req({"medialake-uploaded-by": "someone-else"})
        assert _attributed_user(HUMAN_CTX, req) == "human-1"

    def test_ctx_without_is_service_defaults_to_caller(self):
        bare = SimpleNamespace(user_id="u-x", tenant_id="t-1")
        assert _attributed_user(bare, _req({"medialake-uploaded-by": "spoof"})) == "u-x"
