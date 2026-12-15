"""User create and update bodies take camelCase names only.

Found by post-deploy validation: ``POST /users`` accepted ``given_name`` and
``givenName`` alike, while ``POST /tenants`` (``firstAdmin``) accepted only
``givenName``. One spelling per field now — the camelCase one every response and the
frontend already use. A snake_case key is an unknown field.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from users.api.models import CreateUserRequest, UpdateUserRequest


class TestCreate:
    def test_camel_case_body(self):
        req = CreateUserRequest.model_validate(
            {"email": "a@example.com", "givenName": "Ada", "familyName": "L", "tenantId": "t1"}
        )
        assert (req.given_name, req.family_name, req.tenant_id) == ("Ada", "L", "t1")

    @pytest.mark.parametrize("key", ["given_name", "family_name", "tenant_id"])
    def test_snake_case_key_is_refused(self, key):
        with pytest.raises(ValidationError) as exc:
            CreateUserRequest.model_validate({"email": "a@example.com", key: "x"})
        assert "extra" in str(exc.value).lower()


class TestUpdate:
    def test_camel_case_body(self):
        req = UpdateUserRequest.model_validate({"givenName": "Ada"})
        assert req.given_name == "Ada"

    def test_snake_case_key_is_refused(self):
        with pytest.raises(ValidationError):
            UpdateUserRequest.model_validate({"given_name": "Ada"})
