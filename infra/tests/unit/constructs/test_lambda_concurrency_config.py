"""Lambda concurrency settings: the config hierarchy and where it is applied.

``infrastructure.lambda.provisioned_concurrency`` resolves per function, from the
most specific level down: ``functions`` > ``categories`` > ``default``.
``infrastructure.lambda.reserved_concurrency`` resolves the same way, with the value
set in code as a level between ``functions`` and ``categories``, and an ``enabled``
switch that turns reservations off for the whole deployment. Both are applied by
``LambdaFactory`` when a function is built, so these tests synthesize real functions
and read the template.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aws_cdk import App, Stack, assertions
from pydantic import ValidationError

from config.defaults import LAMBDA_DEFAULTS
from config.models.merged_models import (
    LambdaConfig,
    ProvisionedConcurrencyConfig,
    ReservedConcurrencyConfig,
)
from constants import ApiGateway
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps

ENTRY = "backend/src/platform_ops/api"


def _lambda_config(**overrides) -> LambdaConfig:
    return LambdaConfig.model_validate({**LAMBDA_DEFAULTS, **overrides})


def _factory(lambda_config: LambdaConfig) -> tuple[Stack, LambdaFactory]:
    stack = Stack(App(), "TestStack")
    # The factory reads only infrastructure.lambda_config from the merged config.
    config = SimpleNamespace(infrastructure=SimpleNamespace(lambda_config=lambda_config))
    factory = LambdaFactory(
        stack,
        "LambdaFactory",
        props=LambdaFactoryProps(
            environment="dev",
            resource_prefix="ml2",
            event_bus_name="ml2-dev-events",
            enable_function_alarms=False,
        ),
        config=config,  # type: ignore[arg-type]
    )
    return stack, factory


def _reserved(stack: Stack) -> list[object]:
    functions = assertions.Template.from_stack(stack).find_resources("AWS::Lambda::Function")
    return [
        body["Properties"]["ReservedConcurrentExecutions"]
        for body in functions.values()
        if "ReservedConcurrentExecutions" in body["Properties"]
    ]


def _provisioned(stack: Stack) -> list[int]:
    aliases = assertions.Template.from_stack(stack).find_resources("AWS::Lambda::Alias")
    return [
        body["Properties"]["ProvisionedConcurrencyConfig"]["ProvisionedConcurrentExecutions"]
        for body in aliases.values()
        if "ProvisionedConcurrencyConfig" in body["Properties"]
    ]


class TestProvisionedConcurrencyResolution:
    def test_defaults_give_an_unlisted_function_nothing_but_the_authorizer(self):
        pc = ProvisionedConcurrencyConfig()
        assert pc.resolve("jobs-api", "api") == 0
        assert pc.resolve("purge") == 0
        assert pc.resolve("custom-authorizer", "authorizer") == (
            ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY
        )

    def test_an_unset_category_falls_back_to_the_default(self):
        pc = ProvisionedConcurrencyConfig(default=2)
        assert pc.resolve("jobs-api", "api") == 2

    def test_a_category_wins_over_the_default(self):
        pc = ProvisionedConcurrencyConfig.model_validate({"default": 2, "categories": {"api": 1}})
        assert pc.resolve("jobs-api", "api") == 1
        assert pc.resolve("purge") == 2

    def test_a_function_wins_over_its_category(self):
        pc = ProvisionedConcurrencyConfig.model_validate(
            {"categories": {"api": 1}, "functions": {"jobs-api": 3}}
        )
        assert pc.resolve("jobs-api", "api") == 3
        assert pc.resolve("search-api", "api") == 1

    def test_an_explicit_zero_on_the_authorizer_turns_it_off(self):
        """What the workshop sets, so raising another default can't re-enable it."""
        pc = ProvisionedConcurrencyConfig.model_validate({"categories": {"authorizer": 0}})
        assert pc.resolve("custom-authorizer", "authorizer") == 0

    def test_an_unknown_category_is_rejected(self):
        with pytest.raises(ValidationError):
            ProvisionedConcurrencyConfig.model_validate({"categories": {"workers": 1}})

    def test_a_function_value_out_of_range_is_rejected(self):
        with pytest.raises(ValidationError):
            ProvisionedConcurrencyConfig.model_validate({"functions": {"jobs-api": 101}})


class TestDefaults:
    def test_the_authorizer_keeps_forty_warm_instances(self):
        """Gateway delegated calls reach the authorizer once per tool call, so the Agent Fabric keeps 40 warm, not main's 5."""
        pc = _lambda_config().provisioned_concurrency
        assert pc.resolve("custom-authorizer", "authorizer") == 40

    def test_search_keeps_one_warm_instance(self):
        pc = _lambda_config().provisioned_concurrency
        assert pc.resolve("search-api", "api") == 1

    def test_a_tams_asset_page_finds_warm_media_and_assets_apis(self):
        """Three concurrent segment reads hit the media API; the asset read, the
        playback resolve and the viewer check hit the assets API."""
        pc = _lambda_config().provisioned_concurrency
        assert pc.resolve("media-api", "api") == 3
        assert pc.resolve("assets-api", "api") == 2

    def test_base_config_carries_the_same_function_values(self):
        """base-config.json is what deploys; it must not drift from the model default."""
        base = json.loads((Path(__file__).resolve().parents[3] / "base-config.json").read_text())
        functions = base["infrastructure"]["lambda"]["provisioned_concurrency"]["functions"]
        assert functions == ProvisionedConcurrencyConfig().functions

    def test_base_config_warms_thirty_authorizers(self):
        """A TAMS asset page load sends about 30 authorizer calls at once."""
        base = json.loads((Path(__file__).resolve().parents[3] / "base-config.json").read_text())
        pc = ProvisionedConcurrencyConfig.model_validate(
            base["infrastructure"]["lambda"]["provisioned_concurrency"]
        )
        assert pc.resolve("custom-authorizer", "authorizer") == 30

    def test_the_authorizer_reserves_nothing(self):
        rc = _lambda_config().reserved_concurrency
        assert rc.resolve("custom-authorizer", "authorizer") is None

    def test_the_removed_flat_key_is_rejected(self):
        with pytest.raises(ValidationError):
            _lambda_config(provisioned_concurrency_api=1)


class TestFactoryAppliesProvisionedConcurrency:
    def test_an_api_function_gets_the_api_category(self):
        stack, factory = _factory(
            _lambda_config(provisioned_concurrency={"categories": {"api": 2}})
        )
        factory.custom_function(
            "ApiFn", entry=ENTRY, function_name="jobs-api", profile=_api_profile()
        )
        factory.worker_function("WorkerFn", entry=ENTRY, function_name="purge")
        assert _provisioned(stack) == [2]

    def test_a_function_override_reaches_a_worker(self):
        stack, factory = _factory(
            _lambda_config(provisioned_concurrency={"functions": {"purge": 1}})
        )
        factory.worker_function("WorkerFn", entry=ENTRY, function_name="purge")
        assert _provisioned(stack) == [1]

    def test_the_default_config_provisions_nothing(self):
        stack, factory = _factory(_lambda_config())
        factory.custom_function(
            "ApiFn", entry=ENTRY, function_name="jobs-api", profile=_api_profile()
        )
        assert _provisioned(stack) == []


class TestReservedConcurrencyResolution:
    def test_nothing_set_means_no_reservation(self):
        assert ReservedConcurrencyConfig().resolve("purge") is None

    def test_the_code_value_is_kept_by_default(self):
        assert ReservedConcurrencyConfig().resolve("purge", in_code=10) == 10

    def test_a_function_entry_replaces_the_code_value(self):
        rc = ReservedConcurrencyConfig(functions={"purge": 3})
        assert rc.resolve("purge", in_code=10) == 3

    def test_the_code_value_outranks_category_and_default(self):
        rc = ReservedConcurrencyConfig.model_validate({"default": 2, "categories": {"api": 4}})
        assert rc.resolve("assets-api", "api", in_code=10) == 10

    def test_a_category_wins_over_the_default(self):
        rc = ReservedConcurrencyConfig.model_validate({"default": 2, "categories": {"api": 4}})
        assert rc.resolve("assets-api", "api") == 4
        assert rc.resolve("purge") == 2

    def test_disabled_overrides_every_level(self):
        rc = ReservedConcurrencyConfig.model_validate(
            {"enabled": False, "default": 2, "categories": {"api": 4}, "functions": {"purge": 3}}
        )
        assert rc.resolve("purge", in_code=10) is None
        assert rc.resolve("assets-api", "api") is None

    def test_zero_is_rejected(self):
        """A reservation of 0 stops a function from running at all."""
        with pytest.raises(ValidationError):
            ReservedConcurrencyConfig(functions={"purge": 0})
        with pytest.raises(ValidationError):
            ReservedConcurrencyConfig(default=0)


class TestFactoryAppliesReservedConcurrency:
    def test_a_function_entry_replaces_the_value_in_code(self):
        stack, factory = _factory(_lambda_config(reserved_concurrency={"functions": {"purge": 3}}))
        factory.worker_function(
            "WorkerFn", entry=ENTRY, function_name="purge", reserved_concurrent_executions=10
        )
        assert _reserved(stack) == [3]

    def test_the_api_category_reaches_api_functions_only(self):
        stack, factory = _factory(_lambda_config(reserved_concurrency={"categories": {"api": 4}}))
        factory.custom_function(
            "ApiFn", entry=ENTRY, function_name="assets-api", profile=_api_profile()
        )
        factory.worker_function("WorkerFn", entry=ENTRY, function_name="purge")
        assert _reserved(stack) == [4]

    def test_a_function_entry_replaces_the_profile_value(self):
        from constructs.compute.lambda_profiles import LambdaProfiles

        stack, factory = _factory(_lambda_config(reserved_concurrency={"functions": {"purge": 3}}))
        factory.worker_function(
            "WorkerFn",
            entry=ENTRY,
            function_name="purge",
            profile=LambdaProfiles.custom(
                "capped",
                memory_size_mb=512,
                timeout_seconds=60,
                description="capped",
                reserved_concurrent_executions=5,
            ),
        )
        assert _reserved(stack) == [3]

    def test_reservations_are_kept_by_default(self):
        stack, factory = _factory(_lambda_config())
        factory.worker_function(
            "WorkerFn", entry=ENTRY, function_name="purge", reserved_concurrent_executions=10
        )
        assert _reserved(stack) == [10]

    def test_disabling_drops_a_reservation_passed_in_code(self):
        stack, factory = _factory(_lambda_config(reserved_concurrency={"enabled": False}))
        factory.worker_function(
            "WorkerFn", entry=ENTRY, function_name="purge", reserved_concurrent_executions=10
        )
        assert _reserved(stack) == []

    def test_disabling_drops_a_reservation_carried_by_the_profile(self):
        from constructs.compute.lambda_profiles import LambdaProfiles

        stack, factory = _factory(_lambda_config(reserved_concurrency={"enabled": False}))
        factory.worker_function(
            "WorkerFn",
            entry=ENTRY,
            function_name="purge",
            profile=LambdaProfiles.custom(
                "capped",
                memory_size_mb=512,
                timeout_seconds=60,
                description="capped",
                reserved_concurrent_executions=5,
            ),
        )
        assert _reserved(stack) == []


def _api_profile():
    from constructs.compute.lambda_profiles import LambdaProfiles

    return LambdaProfiles.API


class TestRegisteredSettingsReachAFactoryWithoutConfig:
    """Production factories get no MergedConfig; they read the registered settings."""

    @staticmethod
    def _stack_with_settings(environment: str) -> tuple[App, Stack]:
        from constructs.compute.lambda_settings import LambdaSettings

        app = App()
        LambdaSettings(
            app,
            resource_prefix="ml2",
            environment=environment,
            lambda_config=_lambda_config(reserved_concurrency={"enabled": False}),
        )
        return app, Stack(app, "TestStack")

    @staticmethod
    def _worker(stack: Stack, environment: str) -> None:
        factory = LambdaFactory(
            stack,
            f"LambdaFactory{environment}",
            props=LambdaFactoryProps(
                environment=environment,
                resource_prefix="ml2",
                event_bus_name="ml2-events",
                enable_function_alarms=False,
            ),
        )
        factory.worker_function(
            f"WorkerFn{environment}",
            entry=ENTRY,
            function_name=f"purge-{environment}",
            reserved_concurrent_executions=10,
        )

    def test_the_settings_apply_to_their_environment(self):
        _app, stack = self._stack_with_settings("dev")
        self._worker(stack, "dev")
        assert _reserved(stack) == []

    def test_another_environment_is_unaffected(self):
        _app, stack = self._stack_with_settings("dev")
        self._worker(stack, "prod")
        assert _reserved(stack) == [10]

    def test_without_registered_settings_nothing_changes(self):
        stack = Stack(App(), "TestStack")
        self._worker(stack, "dev")
        assert _reserved(stack) == [10]
