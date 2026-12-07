"""Language and appearance preferences: what the backend stores and reports.

The frontend keeps appearance and language locally for the signed-out pages and
treats these settings as the source of truth once signed in. That needs the backend
to say which namespaces the user actually saved (``savedNamespaces``), and to refuse
a language the UI has no translations for.
"""

from __future__ import annotations

import os

import boto3
import pytest
from moto import mock_aws
from pydantic import ValidationError

TABLE = "test-me-preferences"


@pytest.fixture
def repo():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        from repository import MeRepository

        yield MeRepository(TABLE)


class TestSavedNamespaces:
    def test_a_new_user_has_saved_nothing(self, repo):
        settings = repo.get_settings("t-1", "u-1")
        assert settings["savedNamespaces"] == []
        assert settings["localization"]["language"] == "en"  # the default, not a choice

    def test_saving_a_language_marks_only_localization(self, repo):
        updated = repo.update_settings("t-1", "u-1", {"localization": {"language": "fr"}})
        assert updated["savedNamespaces"] == ["localization"]
        assert updated["localization"]["language"] == "fr"
        assert repo.get_settings("t-1", "u-1")["savedNamespaces"] == ["localization"]

    def test_a_namespace_filter_reports_only_requested_namespaces(self, repo):
        repo.update_settings("t-1", "u-1", {"localization": {"language": "fr"}})
        repo.update_settings("t-1", "u-1", {"appearance": {"theme": "aurora"}})
        only = repo.get_settings("t-1", "u-1", ["appearance"])
        assert only["savedNamespaces"] == ["appearance"]
        assert "localization" not in only


class TestLocalizationValidation:
    def _patch(self, localization):
        from models import UpdateSettingsRequest

        return UpdateSettingsRequest.model_validate({"localization": localization})

    @pytest.mark.parametrize("language", ["en", "fr"])
    def test_supported_languages_are_accepted(self, language):
        assert self._patch({"language": language}).localization == {"language": language}

    @pytest.mark.parametrize("language", ["de", "", "EN", None, 1])
    def test_unsupported_language_is_rejected(self, language):
        with pytest.raises(ValidationError):
            self._patch({"language": language})

    def test_unknown_key_is_rejected(self):
        with pytest.raises(ValidationError):
            self._patch({"locale": "fr"})

    def test_timezone_must_be_iana(self):
        assert self._patch({"timezone": "Europe/Paris"}).localization["timezone"] == "Europe/Paris"
        with pytest.raises(ValidationError):
            self._patch({"timezone": "Mars/Olympus"})

    def test_null_timezone_means_the_device_zone(self):
        assert self._patch({"timezone": None}).localization == {"timezone": None}

    def test_date_format_is_not_a_setting(self):
        """Dates follow the language's locale; a fixed pattern would fight it."""
        with pytest.raises(ValidationError):
            self._patch({"dateFormat": "DD/MM/YYYY"})


def test_default_timezone_is_the_device_zone():
    from models import SETTINGS_DEFAULTS

    assert SETTINGS_DEFAULTS["localization"] == {"language": "en", "timezone": None}


class TestAppearanceValidation:
    """Appearance accepts exactly what the theme store saves."""

    @staticmethod
    def _patch(appearance):
        from models import UpdateSettingsRequest

        return UpdateSettingsRequest.model_validate({"appearance": appearance})

    def test_the_theme_stores_payload_is_accepted(self):
        payload = {
            "theme": "tokyo-night",
            "tier": "builtin",
            "mode": "light",
            "reduceEffects": True,
        }
        assert self._patch(payload).appearance == payload

    def test_a_custom_theme_uuid_is_a_theme_id(self):
        self._patch({"theme": "2f1c7e0a-8f3b-4b9e-9a51-6f0f8f8f0c11", "tier": "custom"})

    @pytest.mark.parametrize(
        "bad",
        [
            {"visualMode": "glass"},  # retired
            {"customColors": {"primary": "#fff"}},  # retired
            {"mode": "sepia"},
            {"theme": "../../etc"},
            {"theme": "x" * 65},
            {"tier": "tenant"},
            {"reduceEffects": "yes"},
            {"anything": 1},
        ],
    )
    def test_anything_else_is_rejected(self, bad):
        with pytest.raises(ValidationError):
            self._patch(bad)

    def test_notifications_is_no_longer_a_namespace(self):
        from models import UpdateSettingsRequest

        with pytest.raises(ValidationError):
            UpdateSettingsRequest.model_validate({"notifications": {"emailEnabled": False}})

    def test_the_settings_view_has_no_retired_namespaces(self, repo):
        view = repo.get_settings("t-1", "u-1")
        assert set(view) == {"appearance", "localization", "onboarding", "savedNamespaces"}
        assert set(view["appearance"]) == {
            "mode",
            "theme",
            "tier",
            "reduceEffects",
            "showAgentDock",
        }


class TestPersonalSettings:
    """Appearance and language follow the person; onboarding is per tenant."""

    def test_appearance_and_language_carry_across_tenants(self, repo):
        repo.update_settings(
            "t-a", "u-1", {"appearance": {"mode": "light"}, "localization": {"language": "fr"}}
        )
        other = repo.get_settings("t-b", "u-1")
        assert other["appearance"]["mode"] == "light"
        assert other["localization"]["language"] == "fr"
        assert other["savedNamespaces"] == ["appearance", "localization"]

    def test_onboarding_stays_per_tenant(self, repo):
        repo.update_settings("t-a", "u-1", {"onboarding": {"promptsDisabled": True}})
        assert repo.get_settings("t-b", "u-1")["onboarding"]["promptsDisabled"] is False
        assert repo.get_settings("t-a", "u-1")["savedNamespaces"] == ["onboarding"]

    def test_one_patch_across_both_scopes_returns_both(self, repo):
        result = repo.update_settings(
            "t-a", "u-1", {"appearance": {"mode": "light"}, "onboarding": {"promptsDisabled": True}}
        )
        assert result["appearance"]["mode"] == "light"
        assert result["onboarding"]["promptsDisabled"] is True

    def test_another_persons_settings_are_separate(self, repo):
        repo.update_settings("t-a", "u-1", {"appearance": {"mode": "light"}})
        assert repo.get_settings("t-a", "u-2")["appearance"]["mode"] == "dark"


class TestStoredSearchFilters:
    def test_filters_are_capped(self):
        from models import CreateSavedSearchRequest, RecordSearchHistoryRequest

        huge = {"values": {"k": ["x" * 100] * 100}}
        for model, body in (
            (CreateSavedSearchRequest, {"name": "n", "query": "q"}),
            (RecordSearchHistoryRequest, {"query": "q"}),
        ):
            body["filters"] = huge
            with pytest.raises(ValidationError):
                model.model_validate(body)
            body["filters"] = {"values": {"asset.type": ["image"]}}
            model.model_validate(body)


class TestAgentDockPreference:
    """``appearance.showAgentDock``: the "Ask the assistant" box at the bottom of pages."""

    def test_it_is_on_until_the_user_turns_it_off(self, repo):
        assert repo.get_settings("t-1", "u-1")["appearance"]["showAgentDock"] is True
        updated = repo.update_settings("t-1", "u-1", {"appearance": {"showAgentDock": False}})
        assert updated["appearance"]["showAgentDock"] is False
        # The theme is untouched: the namespace is deep-merged.
        assert updated["appearance"]["theme"] == "slate"

    def _patch(self, appearance):
        from models import UpdateSettingsRequest

        return UpdateSettingsRequest.model_validate({"appearance": appearance})

    @pytest.mark.parametrize("value", [True, False])
    def test_a_boolean_is_accepted(self, value):
        assert self._patch({"showAgentDock": value}).appearance == {"showAgentDock": value}

    @pytest.mark.parametrize("value", ["false", 0, 1, None])
    def test_anything_else_is_rejected(self, value):
        with pytest.raises(ValidationError):
            self._patch({"showAgentDock": value})
