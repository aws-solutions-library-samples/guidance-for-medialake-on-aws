"""``network.private_deployment`` in deploy-config.yaml.

One switch, off by default: the REST API and the web UI go private together, because
neither works alone. These pin the shape rules that need no AWS access, and the
cross-field rules that tie it to the rest of the environment (it replaces CloudFront).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from config.models.network_models import NetworkConfig, PrivateDeploymentConfig
from config.models.yaml_models import DeploymentConfigYAML
from tests.unit.config.test_config_manager import create_deploy_config

CERT = "arn:aws:acm:us-east-1:123456789012:certificate/12345678-1234-1234-1234-123456789012"


def _private(**kw) -> dict:
    return {
        "enabled": True,
        "domain_name": "medialake.corp.example.com",
        "certificate_arn": CERT,
        "allowed_cidrs": ["10.20.0.0/16"],
        **kw,
    }


def _environment(**overrides) -> dict:
    """A valid ``dev`` environment with the given keys set on it."""
    raw = create_deploy_config("dev")
    # The certificate in CERT is in us-east-1, so the environment is too.
    raw["environments"]["dev"].update({"aws_region": "us-east-1", **overrides})
    return raw


class TestDefaults:
    def test_it_is_off(self):
        assert NetworkConfig().private_deployment.enabled is False

    def test_it_does_not_need_an_existing_vpc(self):
        net = NetworkConfig.model_validate({"private_deployment": _private()})
        assert net.private_deployment.enabled
        assert not net.uses_existing_vpc


class TestOneSwitch:
    """The API and the UI cannot be made private one at a time."""

    @pytest.mark.parametrize("old_key", ["private_api", "private_ui"])
    def test_the_two_separate_settings_are_gone(self, old_key):
        with pytest.raises(PydanticValidationError, match=old_key):
            NetworkConfig.model_validate({old_key: {"enabled": True}})

    def test_a_bare_true_is_refused_because_it_names_no_domain(self):
        with pytest.raises(PydanticValidationError):
            NetworkConfig.model_validate({"private_deployment": True})


class TestPrivateDeployment:
    def test_a_complete_config_is_accepted(self):
        cfg = PrivateDeploymentConfig.model_validate(_private())
        assert cfg.domain_name == "medialake.corp.example.com"
        assert cfg.certificate_region == "us-east-1"

    def test_the_domain_is_normalized(self):
        cfg = PrivateDeploymentConfig.model_validate(
            _private(domain_name="  MediaLake.Corp.Example.com. ")
        )
        assert cfg.domain_name == "medialake.corp.example.com"

    @pytest.mark.parametrize("missing", ["domain_name", "certificate_arn", "allowed_cidrs"])
    def test_enabled_needs_the_domain_the_certificate_and_a_caller_network(self, missing):
        raw = _private()
        del raw[missing]
        with pytest.raises(PydanticValidationError, match=missing):
            PrivateDeploymentConfig.model_validate(raw)

    def test_disabled_needs_nothing(self):
        assert PrivateDeploymentConfig.model_validate({"enabled": False}).enabled is False

    def test_the_domain_must_be_a_domain(self):
        with pytest.raises(PydanticValidationError, match="not a valid domain"):
            PrivateDeploymentConfig.model_validate(_private(domain_name="not a domain"))

    @pytest.mark.parametrize("name", ["ui.corp.internal", "medialake.local", "app.corp"])
    def test_a_private_use_domain_is_refused_early(self, name):
        """Found on a deploy: AgentCore Identity refused a ``.internal`` return URL.

        The stack update failed late with "Invalid redirect url"; the config check
        says so before anything is created.
        """
        with pytest.raises(PydanticValidationError, match="private-use name"):
            PrivateDeploymentConfig.model_validate(_private(domain_name=name))

    def test_the_domain_is_not_a_bucket_name_so_it_may_be_long(self):
        # The UI bucket keeps its platform name; the load balancer rewrites Host to it.
        long_name = "a" * 60 + ".corp.example.com"
        cfg = PrivateDeploymentConfig.model_validate(_private(domain_name=long_name))
        assert cfg.domain_name == long_name

    def test_the_certificate_must_be_an_acm_arn(self):
        with pytest.raises(PydanticValidationError, match="ACM certificate"):
            PrivateDeploymentConfig.model_validate(_private(certificate_arn="arn:aws:s3:::bucket"))

    @pytest.mark.parametrize("bad", ["not-a-cidr", "10.0.0.1/8", "0.0.0.0/0"])
    def test_a_bad_range_is_refused(self, bad):
        with pytest.raises(PydanticValidationError):
            PrivateDeploymentConfig.model_validate(_private(allowed_cidrs=[bad]))

    def test_a_repeated_range_is_refused(self):
        with pytest.raises(PydanticValidationError, match="must not repeat"):
            PrivateDeploymentConfig.model_validate(
                _private(allowed_cidrs=["10.0.0.0/8", "10.0.0.0/8"])
            )

    def test_an_unknown_key_is_refused(self):
        with pytest.raises(PydanticValidationError):
            PrivateDeploymentConfig.model_validate(_private(vpc_endpoint="vpce-1"))

    def test_a_zone_needs_both_its_id_and_its_name(self):
        with pytest.raises(PydanticValidationError, match="both hosted_zone_id"):
            PrivateDeploymentConfig.model_validate(_private(hosted_zone_id="Z123"))

    def test_the_domain_must_be_in_the_zone(self):
        with pytest.raises(PydanticValidationError, match="not in hosted zone"):
            PrivateDeploymentConfig.model_validate(
                _private(hosted_zone_id="Z123", hosted_zone_name="other.example.net")
            )


class TestWithTheEnvironment:
    def test_a_complete_private_deployment_is_accepted(self):
        env = DeploymentConfigYAML.model_validate(
            _environment(network={"private_deployment": _private()}, mcp_access={"enabled": False})
        ).environments["dev"]
        assert env.network.private_deployment.enabled

    def test_it_replaces_cloudfront_so_mcp_access_must_be_off(self):
        with pytest.raises(PydanticValidationError, match="mcp_access.enabled: false"):
            DeploymentConfigYAML.model_validate(
                _environment(network={"private_deployment": _private()})
            )

    def test_it_refuses_a_cloudfront_custom_domain(self):
        with pytest.raises(PydanticValidationError, match="replaces CloudFront"):
            DeploymentConfigYAML.model_validate(
                _environment(
                    network={"private_deployment": _private()},
                    mcp_access={"enabled": False},
                    cloudfront={
                        "custom_domain": {
                            "domain_name": "app.example.com",
                            "certificate_arn": CERT,
                        }
                    },
                )
            )

    def test_the_certificate_must_be_in_the_environments_region(self):
        wrong = CERT.replace("us-east-1", "eu-west-1")
        with pytest.raises(PydanticValidationError, match="environment's region"):
            DeploymentConfigYAML.model_validate(
                _environment(
                    network={"private_deployment": _private(certificate_arn=wrong)},
                    mcp_access={"enabled": False},
                )
            )
