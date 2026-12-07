"""Tests for deriving an integration's technical ``name`` from its display name.

The create form collects only a friendly name; the service derives the key the
credential-resolution path looks integrations up by, and suffixes it until it is
free within the tenant. Callers that send an explicit ``name`` keep today's
behaviour, including the 409 on a collision.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from integrations.domain.integration_name import (
    MAX_NAME_LENGTH,
    derive_integration_name,
    slugify_display_name,
)
from integrations.domain.models import (
    AuthMethod,
    CreateIntegrationRequest,
    IntegrationType,
)
from integrations.domain.services import (
    IntegrationNameConflictError,
    IntegrationService,
)

# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestSlugifyDisplayName:
    def test_lowercases_and_hyphenates(self) -> None:
        assert slugify_display_name("OpenAI Production Key") == "openai-production-key"

    def test_collapses_runs_and_trims_edges(self) -> None:
        assert slugify_display_name("  --My__Key!! (v2)  ") == "my-key-v2"

    def test_falls_back_when_nothing_is_sluggable(self) -> None:
        assert slugify_display_name("★★★") == "integration"
        assert slugify_display_name("") == "integration"

    def test_never_exceeds_the_name_limit(self) -> None:
        slug = slugify_display_name("a" * 500)
        assert len(slug) == MAX_NAME_LENGTH

    @settings(max_examples=200)
    @given(st.text(max_size=300))
    def test_output_matches_slug_grammar(self, display_name: str) -> None:
        slug = slugify_display_name(display_name)
        assert 1 <= len(slug) <= MAX_NAME_LENGTH
        assert slug == slug.lower()
        assert not slug.startswith("-") and not slug.endswith("-")
        assert all(c.isalnum() and c.isascii() or c == "-" for c in slug)
        assert "--" not in slug


class TestDeriveIntegrationName:
    def test_returns_bare_slug_when_free(self) -> None:
        assert derive_integration_name("My Key", lambda _: False) == "my-key"

    def test_suffixes_until_free(self) -> None:
        taken = {"my-key", "my-key-2", "my-key-3"}
        assert derive_integration_name("My Key", taken.__contains__) == "my-key-4"

    def test_suffixed_name_stays_within_limit(self) -> None:
        long_name = "k" * 300
        base = slugify_display_name(long_name)
        name = derive_integration_name(long_name, {base}.__contains__)
        assert len(name) <= MAX_NAME_LENGTH
        assert name.endswith("-2")


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


def _request(**overrides: Any) -> CreateIntegrationRequest:
    payload: dict[str, Any] = {
        "type": IntegrationType.INFERENCE_PROVIDER,
        "auth_method": AuthMethod.API_KEY,
        "credentials": {"apiKey": "sk-test-key-12345678"},
    }
    payload.update(overrides)
    return CreateIntegrationRequest(**payload)


class TestCreateIntegrationRequestNames:
    def test_display_name_alone_is_accepted(self) -> None:
        req = _request(display_name="OpenAI Production")
        assert req.name == ""
        assert req.display_name == "OpenAI Production"

    def test_explicit_name_alone_is_still_accepted(self) -> None:
        req = _request(name="openai-prod")
        assert req.name == "openai-prod"

    def test_camel_case_alias_is_accepted(self) -> None:
        req = CreateIntegrationRequest.model_validate(
            {
                "displayName": "Friendly",
                "type": "inference_provider",
                "authMethod": "api_key",
                "credentials": {"apiKey": "sk-test-key-12345678"},
            }
        )
        assert req.display_name == "Friendly"

    def test_rejects_when_both_names_are_blank(self) -> None:
        with pytest.raises(ValidationError, match="displayName is required"):
            _request(name="  ", display_name="")


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


@dataclass
class FakeContext:
    tenant_id: str = "t-001"
    user_id: str = "user-001"


def _service(repo: MagicMock) -> IntegrationService:
    secrets = MagicMock()
    secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:new"
    return IntegrationService(
        repository=repo,
        secrets_gateway=secrets,
        event_publisher=MagicMock(),
        id_generator=lambda: "id-0001",
    )


class TestServiceDerivesName:
    def test_derives_name_from_display_name(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None

        result = _service(repo).create_integration(
            FakeContext(), _request(display_name="OpenAI Production Key")
        )

        assert result.name == "openai-production-key"
        assert result.display_name == "OpenAI Production Key"
        repo.get_by_name.assert_called_with("t-001", "openai-production-key")

    def test_derived_name_is_suffixed_on_collision(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        taken = {"openai", "openai-2"}
        repo.get_by_name.side_effect = lambda _tenant, name: (
            {"name": name, "status": "active"} if name in taken else None
        )

        result = _service(repo).create_integration(FakeContext(), _request(display_name="OpenAI"))

        assert result.name == "openai-3"

    def test_explicit_name_collision_is_still_a_conflict(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = {"name": "openai", "status": "active"}

        with pytest.raises(IntegrationNameConflictError) as exc_info:
            _service(repo).create_integration(
                FakeContext(), _request(name="openai", display_name="OpenAI")
            )
        assert exc_info.value.name == "openai"

    def test_explicit_name_is_kept_verbatim(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None

        result = _service(repo).create_integration(
            FakeContext(), _request(name="My_Explicit.Name", display_name="Whatever")
        )

        assert result.name == "My_Explicit.Name"

    def test_created_event_carries_the_derived_name(self) -> None:
        repo = MagicMock()
        repo.count_by_tenant.return_value = 0
        repo.get_by_name.return_value = None
        publisher = MagicMock()
        secrets = MagicMock()
        secrets.create_secret.return_value = "arn:aws:secretsmanager:us-east-1:123:secret:new"
        svc = IntegrationService(
            repository=repo,
            secrets_gateway=secrets,
            event_publisher=publisher,
            id_generator=lambda: "id-0001",
        )

        svc.create_integration(FakeContext(), _request(display_name="Fal Key"))

        # A MagicMock exposes ``.publish``, so the service takes the legacy path and
        # flattens the event into ``detail``.
        detail = publisher.publish.call_args.kwargs["detail"]
        assert detail["integration_name"] == "fal-key"
