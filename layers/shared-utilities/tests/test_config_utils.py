"""Tests for config_utils module — secret/SSM caching, TTL expiry, env helpers.

Uses moto for Secrets Manager and SSM mocking.
"""

from __future__ import annotations

import json
import time

import boto3
import pytest
from moto import mock_aws
from shared_utilities.config_utils import (
    clear_caches,
    get_env,
    get_env_bool,
    get_env_int,
    get_feature_flag,
    get_secret,
    get_ssm_parameter,
)


@pytest.fixture(autouse=True)
def _reset_config_caches():
    """Reset module-level caches and clients between tests."""
    import shared_utilities.config_utils as cu

    cu._secret_cache.clear()
    cu._ssm_cache.clear()
    cu._secrets_client = None
    cu._ssm_client = None
    clear_caches()
    yield
    cu._secret_cache.clear()
    cu._ssm_cache.clear()
    cu._secrets_client = None
    cu._ssm_client = None


class TestGetEnv:
    """Test environment variable helpers."""

    def test_returns_value(self, monkeypatch):
        monkeypatch.setenv("MY_VAR", "hello")
        assert get_env("MY_VAR") == "hello"

    def test_returns_default(self):
        assert get_env("NONEXISTENT", default="fallback") == "fallback"

    def test_required_raises(self):
        with pytest.raises(ValueError, match="Required environment variable"):
            get_env("NONEXISTENT", required=True)

    def test_required_with_value(self, monkeypatch):
        monkeypatch.setenv("MY_VAR", "ok")
        assert get_env("MY_VAR", required=True) == "ok"

    def test_empty_returns_empty_string(self):
        assert get_env("NONEXISTENT") == ""


class TestGetEnvInt:
    """Test integer environment variable parsing."""

    def test_valid_int(self, monkeypatch):
        monkeypatch.setenv("PORT", "8080")
        assert get_env_int("PORT") == 8080

    def test_invalid_returns_default(self, monkeypatch):
        monkeypatch.setenv("PORT", "abc")
        assert get_env_int("PORT", default=3000) == 3000

    def test_missing_returns_default(self):
        assert get_env_int("NONEXISTENT", default=42) == 42


class TestGetEnvBool:
    """Test boolean environment variable parsing."""

    @pytest.mark.parametrize("val", ["true", "1", "yes", "on", "TRUE", "Yes"])
    def test_truthy_values(self, monkeypatch, val):
        monkeypatch.setenv("FLAG", val)
        assert get_env_bool("FLAG") is True

    @pytest.mark.parametrize("val", ["false", "0", "no", "off", "random"])
    def test_falsy_values(self, monkeypatch, val):
        monkeypatch.setenv("FLAG", val)
        assert get_env_bool("FLAG") is False

    def test_missing_returns_default(self):
        assert get_env_bool("NONEXISTENT", default=True) is True


class TestGetFeatureFlag:
    """Test feature flag resolution."""

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("FEATURE_NEW_SEARCH", "true")
        assert get_feature_flag("new_search") is True

    def test_missing_returns_default(self):
        assert get_feature_flag("nonexistent", default=False) is False


# ---------------------------------------------------------------------------
# Moto integration tests
# ---------------------------------------------------------------------------


@mock_aws
class TestGetSecret:
    """Test Secrets Manager integration with caching."""

    def _create_secret(self, name: str, value: str):
        client = boto3.client("secretsmanager", region_name="us-east-1")
        client.create_secret(Name=name, SecretString=value)

    def test_fetches_json_secret(self):
        self._create_secret("my-secret", json.dumps({"user": "admin", "pass": "s3cret"}))
        result = get_secret("my-secret")
        assert result == {"user": "admin", "pass": "s3cret"}

    def test_fetches_plain_string(self):
        self._create_secret("plain", "just-a-string")
        result = get_secret("plain", parse_json=False)
        assert result == "just-a-string"

    def test_caches_result(self):
        self._create_secret("cached", json.dumps({"key": "val"}))
        result1 = get_secret("cached")
        result2 = get_secret("cached")
        assert result1 == result2


@mock_aws
class TestGetSsmParameter:
    """Test SSM Parameter Store integration with caching."""

    def _create_param(self, name: str, value: str):
        client = boto3.client("ssm", region_name="us-east-1")
        client.put_parameter(Name=name, Value=value, Type="String")

    def test_fetches_parameter(self):
        self._create_param("/app/config", "my-value")
        result = get_ssm_parameter("/app/config")
        assert result == "my-value"

    def test_caches_parameter(self):
        self._create_param("/app/cached", "val")
        r1 = get_ssm_parameter("/app/cached")
        r2 = get_ssm_parameter("/app/cached")
        assert r1 == r2


@mock_aws
class TestGetSsmParameterOptional:
    """Test the never-raising SSM getter used for values written by later stacks."""

    def _create_param(self, name: str, value: str):
        client = boto3.client("ssm", region_name="us-east-1")
        client.put_parameter(Name=name, Value=value, Type="String")

    def test_returns_value_when_present(self):
        from shared_utilities.config_utils import get_ssm_parameter_optional

        self._create_param("/app/present", "the-value")
        assert get_ssm_parameter_optional("/app/present") == "the-value"

    def test_returns_default_when_missing(self):
        """A nonexistent parameter yields the default instead of raising ClientError."""
        from shared_utilities.config_utils import get_ssm_parameter_optional

        assert get_ssm_parameter_optional("/app/missing", "fallback") == "fallback"

    def test_blank_name_returns_default_without_api_call(self):
        from shared_utilities.config_utils import get_ssm_parameter_optional

        assert get_ssm_parameter_optional("", "fallback") == "fallback"
        assert get_ssm_parameter_optional("   ", "fallback") == "fallback"

    def test_blank_value_collapses_to_default(self):
        from shared_utilities.config_utils import get_ssm_parameter_optional

        self._create_param("/app/blank", "   ")
        assert get_ssm_parameter_optional("/app/blank", "fallback") == "fallback"

    def test_default_is_empty_string_by_default(self):
        from shared_utilities.config_utils import get_ssm_parameter_optional

        assert get_ssm_parameter_optional("/app/missing") == ""


@mock_aws
class TestResolveEnvOrSsm:
    """Test value-env-first resolution with runtime SSM fallback."""

    def _create_param(self, name: str, value: str):
        client = boto3.client("ssm", region_name="us-east-1")
        client.put_parameter(Name=name, Value=value, Type="String")

    def test_prefers_direct_value_env(self, monkeypatch):
        from shared_utilities.config_utils import resolve_env_or_ssm

        monkeypatch.setenv("MY_VALUE", "direct")
        monkeypatch.setenv("MY_SSM_PARAM", "/app/should-not-read")
        self._create_param("/app/should-not-read", "from-ssm")
        assert resolve_env_or_ssm("MY_VALUE", "MY_SSM_PARAM") == "direct"

    def test_falls_back_to_ssm_when_value_unset(self, monkeypatch):
        from shared_utilities.config_utils import resolve_env_or_ssm

        monkeypatch.delenv("MY_VALUE", raising=False)
        monkeypatch.setenv("MY_SSM_PARAM", "/app/domain")
        self._create_param("/app/domain", "d123.cloudfront.net")
        assert resolve_env_or_ssm("MY_VALUE", "MY_SSM_PARAM") == "d123.cloudfront.net"

    def test_whitespace_value_env_falls_back_to_ssm(self, monkeypatch):
        from shared_utilities.config_utils import resolve_env_or_ssm

        monkeypatch.setenv("MY_VALUE", "   ")
        monkeypatch.setenv("MY_SSM_PARAM", "/app/domain")
        self._create_param("/app/domain", "d123.cloudfront.net")
        assert resolve_env_or_ssm("MY_VALUE", "MY_SSM_PARAM") == "d123.cloudfront.net"

    def test_returns_default_when_both_unset(self, monkeypatch):
        from shared_utilities.config_utils import resolve_env_or_ssm

        monkeypatch.delenv("MY_VALUE", raising=False)
        monkeypatch.delenv("MY_SSM_PARAM", raising=False)
        assert resolve_env_or_ssm("MY_VALUE", "MY_SSM_PARAM", default="none") == "none"

    def test_returns_default_when_ssm_param_missing(self, monkeypatch):
        """value env unset + SSM path points at a not-yet-created param -> default."""
        from shared_utilities.config_utils import resolve_env_or_ssm

        monkeypatch.delenv("MY_VALUE", raising=False)
        monkeypatch.setenv("MY_SSM_PARAM", "/app/not-created-yet")
        assert resolve_env_or_ssm("MY_VALUE", "MY_SSM_PARAM") == ""


class TestClearCaches:
    """Test cache clearing."""

    def test_clears_all(self):
        import shared_utilities.config_utils as cu

        cu._secret_cache["x"] = ("val", time.time() + 999)
        cu._ssm_cache["y"] = ("val", time.time() + 999)
        clear_caches()
        assert len(cu._secret_cache) == 0
        assert len(cu._ssm_cache) == 0
