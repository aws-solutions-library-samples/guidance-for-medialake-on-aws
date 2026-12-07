"""Config for the us-east-1 CloudFront edge, Cognito WAF, account binding and
environment selection."""

from __future__ import annotations

import os
import sys

import pytest
from pydantic import ValidationError

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
)

from config.deploy_selection import (
    resolve_cloudfront_inputs,
    resolve_environment_account,
    select_environments,
)
from config.errors import ConfigurationError
from config.models.yaml_models import VALID_AWS_REGIONS, EnvironmentConfig
from constants import CloudFront, Regions

BASE = {
    "aws_region": "eu-west-1",
    "cognito": {"initial_user": {"first_name": "A", "last_name": "B", "email": "a@example.com"}},
}
GLOBAL_ACL = "arn:aws:wafv2:us-east-1:123456789012:global/webacl/acl/0000"
CERT = "arn:aws:acm:us-east-1:123456789012:certificate/abc"


def _env(**extra) -> EnvironmentConfig:
    return EnvironmentConfig.model_validate({**BASE, **extra})


class TestCloudFrontWafSchema:
    def test_defaults(self):
        waf = _env().cloudfront.waf
        assert waf.enabled and waf.web_acl_arn is None
        assert waf.rate_limit_per_5min == 10000
        assert waf.logging.enabled and waf.logging.retention_days == 30

    def test_accepts_global_acl(self):
        assert _env(cloudfront={"waf": {"web_acl_arn": GLOBAL_ACL}}).cloudfront.waf.web_acl_arn

    @pytest.mark.parametrize(
        "arn",
        [
            "arn:aws:wafv2:eu-west-1:123456789012:regional/webacl/acl/0000",
            "arn:aws:wafv2:us-east-1:123456789012:regional/webacl/acl/0000",
            "arn:aws:acm:us-east-1:123456789012:certificate/x",
        ],
    )
    def test_rejects_non_cloudfront_acl(self, arn):
        with pytest.raises(ValidationError, match="web_acl_arn"):
            _env(cloudfront={"waf": {"web_acl_arn": arn}})

    @pytest.mark.parametrize("limit", [5, 3_000_000_000])
    def test_rate_limit_bounds(self, limit):
        with pytest.raises(ValidationError, match="rate_limit_per_5min"):
            _env(cloudfront={"waf": {"rate_limit_per_5min": limit}})


class TestCustomDomainSchema:
    def test_byo_certificate(self):
        cd = _env(
            cloudfront={
                "custom_domain": {"domain_name": "App.Example.com.", "certificate_arn": CERT}
            }
        ).cloudfront.custom_domain
        assert cd.domain_name == "app.example.com"

    def test_zone_only_is_enough(self):
        cd = _env(
            cloudfront={
                "custom_domain": {
                    "domain_name": "app.example.com",
                    "hosted_zone_id": "Z1",
                    "hosted_zone_name": "example.com",
                }
            }
        ).cloudfront.custom_domain
        assert cd.certificate_arn is None

    @pytest.mark.parametrize(
        ("custom_domain", "match"),
        [
            (
                {
                    "domain_name": "app.example.com",
                    "certificate_arn": CERT.replace("us-east-1", "eu-west-1"),
                },
                "us-east-1",
            ),
            ({"domain_name": "app.example.com"}, "needs a certificate"),
            (
                {"domain_name": "app.example.com", "hosted_zone_id": "Z1", "certificate_arn": CERT},
                "both",
            ),
            (
                {
                    "domain_name": "app.other.com",
                    "hosted_zone_id": "Z1",
                    "hosted_zone_name": "example.com",
                },
                "not in hosted zone",
            ),
            ({"domain_name": "not a domain", "certificate_arn": CERT}, "valid domain"),
        ],
    )
    def test_rejections(self, custom_domain, match):
        with pytest.raises(ValidationError, match=match):
            _env(cloudfront={"custom_domain": custom_domain})


class TestCognitoWafAndAccount:
    def test_cognito_waf_default_on(self):
        waf = _env().cognito.waf
        assert waf.enabled and waf.rate_limit_per_5min == 2000

    def test_account_id_int_or_string(self):
        assert _env(account_id=12345678901).account_id == "012345678901"
        assert _env(account_id="123456789012").account_id == "123456789012"

    def test_account_id_rejects_garbage(self):
        with pytest.raises(ValidationError, match="12-digit"):
            _env(account_id="12345")


class TestRegionTable:
    def test_schema_uses_region_table(self):
        assert list(Regions.DEPLOYABLE) == VALID_AWS_REGIONS

    def test_validated_regions_are_deployable(self):
        assert set(Regions.VALIDATED) <= set(Regions.DEPLOYABLE)

    def test_unavailable_features(self):
        assert Regions.unavailable_features("us-east-1") == []
        assert "search.bedrock_knowledge_base" in Regions.unavailable_features("ap-south-1")
        assert "bedrock.marengo_embed_3" in Regions.unavailable_features("us-west-2")
        assert "entities.semantic_search" in Regions.unavailable_features("us-west-1")
        assert "entities.semantic_search" not in Regions.unavailable_features("eu-west-2")

    @pytest.mark.parametrize(
        ("name", "member"),
        [
            ("PriceClass_100", "PRICE_CLASS_100"),
            ("PriceClass_200", "PRICE_CLASS_200"),
            ("PriceClass_All", "PRICE_CLASS_ALL"),
        ],
    )
    def test_price_class_member(self, name, member):
        assert CloudFront.price_class_member(name) == member


class TestSelection:
    def test_default_is_all(self):
        assert select_environments(["dev", "euw"], None) == ["dev", "euw"]
        assert select_environments(["dev", "euw"], "") == ["dev", "euw"]

    def test_subset_in_config_order(self):
        assert select_environments(["dev", "euw", "prod"], "prod, dev,dev") == ["dev", "prod"]

    def test_unknown_fails(self):
        with pytest.raises(ConfigurationError, match="qa"):
            select_environments(["dev"], "qa")


class TestAccountBinding:
    def test_unbound_uses_caller(self):
        assert resolve_environment_account(
            "dev", None, "111111111111", explicitly_requested=False
        ) == ("111111111111", None)

    def test_bound_offline_uses_bound(self):
        assert resolve_environment_account(
            "dev", "222222222222", None, explicitly_requested=False
        ) == ("222222222222", None)

    def test_mismatch_skips(self):
        account, reason = resolve_environment_account(
            "prod", "222222222222", "111111111111", explicitly_requested=False
        )
        assert account is None and "222222222222" in reason

    def test_mismatch_when_requested_fails(self):
        with pytest.raises(ConfigurationError):
            resolve_environment_account(
                "prod", "222222222222", "111111111111", explicitly_requested=True
            )


class _Edge:
    def __init__(self, env: EnvironmentConfig):
        self.cloudfront_edge = env.cloudfront


class TestCloudFrontInputs:
    def test_config_wins(self):
        env = _env(
            cloudfront={
                "waf": {"web_acl_arn": GLOBAL_ACL},
                "custom_domain": {"domain_name": "a.example.com", "certificate_arn": CERT},
            }
        )
        inputs = resolve_cloudfront_inputs(_Edge(env), {}.get, environment_count=2)
        assert inputs.domain_name == "a.example.com" and inputs.web_acl_arn == GLOBAL_ACL
        assert inputs.legacy_keys_used == ()

    def test_legacy_context_single_env(self):
        ctx = {
            "custom_domain_name": "b.example.com",
            "certificate_arn": CERT,
            "web_acl_arn": GLOBAL_ACL,
        }
        inputs = resolve_cloudfront_inputs(_Edge(_env()), ctx.get, environment_count=1)
        assert inputs.domain_name == "b.example.com" and inputs.web_acl_arn == GLOBAL_ACL
        assert set(inputs.legacy_keys_used) == {
            "custom_domain_name",
            "certificate_arn",
            "web_acl_arn",
        }

    def test_legacy_context_refused_for_many_envs(self):
        with pytest.raises(ConfigurationError, match="every environment"):
            resolve_cloudfront_inputs(
                _Edge(_env()), {"web_acl_arn": GLOBAL_ACL}.get, environment_count=2
            )

    def test_legacy_context_validated(self):
        with pytest.raises(ConfigurationError):
            resolve_cloudfront_inputs(
                _Edge(_env()),
                {
                    "custom_domain_name": "b.example.com",
                    "certificate_arn": CERT.replace("us-east-1", "eu-west-1"),
                }.get,
                environment_count=1,
            )
