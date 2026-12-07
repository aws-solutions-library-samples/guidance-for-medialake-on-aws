"""The asynchronous provisioning worker — parity with the API Lambda it shares code with.

Provisioning exists twice over as *callers* and once as *code*. These tests pin the
three properties that make that true in the deployed template, because each of them
is silent when it breaks:

- the worker runs ``provisioning_worker.handler`` out of the API's own bundle, so
  there is no second copy of the flow to drift;
- it carries the API's environment, since the flow reads the version catalog,
  event bus and layer configuration straight from it;
- it uses the API's execution role. A second role would need ~15 provisioning
  statements copied onto it, and a copied grant list is one that disagrees later.

What differs is the timeout, which is the entire reason the worker exists: the API
profile caps at 35s, and a create that exceeds it leaves the caller with a timeout
and no way to learn whether infrastructure was built.

"""

import os
import sys
from pathlib import Path

os.environ["POWERTOOLS_TRACE_DISABLED"] = "true"
os.environ["POWERTOOLS_DEV"] = "true"
os.environ["POWERTOOLS_LOG_LEVEL"] = "DEBUG"
os.environ["POWERTOOLS_METRICS_NAMESPACE"] = "test"
os.environ["POWERTOOLS_SERVICE_NAME"] = "test"
os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")

import pytest  # noqa: E402

infrastructure_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(infrastructure_root))

from aws_cdk import App, Environment, assertions  # noqa: E402

from stacks.connector_service_stack import (  # noqa: E402
    ConnectorServiceStack,
    ConnectorServiceStackProps,
)

WORKER_FUNCTION_NAME = "ml2-dev-connector-provisioning"
API_FUNCTION_NAME = "ml2-dev-connectors-api"


@pytest.fixture(scope="module")
def template():
    app = App(context={"environment": "dev"})
    stack = ConnectorServiceStack(
        app,
        "TestConnectorProvisioningStack",
        props=ConnectorServiceStackProps(
            environment="dev",
            event_bus_name="test-events",
            resource_prefix="ml2",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _functions(template):
    return template.find_resources("AWS::Lambda::Function")


def _by_name(template, name):
    for fn in _functions(template).values():
        if fn.get("Properties", {}).get("FunctionName") == name:
            return fn["Properties"]
    raise AssertionError(f"no Lambda named {name}")


def _api_function(template):
    return _by_name(template, API_FUNCTION_NAME)


class TestWorkerExists:
    def test_the_worker_is_deployed(self, template):
        assert _by_name(template, WORKER_FUNCTION_NAME)

    def test_it_enters_the_api_bundle_at_the_worker_handler(self, template):
        # Not ``handler.handler``: that is the APIGatewayRestResolver, which would
        # answer a provisioning payload with a routing failure.
        assert _by_name(template, WORKER_FUNCTION_NAME)["Handler"] == (
            "provisioning_worker.handler"
        )


class TestParityWithTheApiFunction:
    def test_it_shares_the_api_execution_role(self, template):
        worker = _by_name(template, WORKER_FUNCTION_NAME)
        api = _api_function(template)
        assert worker["Role"] == api["Role"], (
            "the worker must share the API role — a separate role means the "
            "provisioning grant list exists twice"
        )

    def test_it_carries_the_api_environment(self, template):
        worker_env = _by_name(template, WORKER_FUNCTION_NAME)["Environment"]["Variables"]
        api_env = _api_function(template)["Environment"]["Variables"]
        # Every variable the flow reads: the version catalog, the artifact bucket,
        # the event bus, the layer ARNs and the resource prefix used to name
        # per-connector resources.
        for key in (
            "CONNECTORS_TABLE",
            "VERSION_TABLE",
            "ARTIFACT_BUCKET",
            "ASSET_API_EXECUTE_ARN",
            "CONNECTOR_LAMBDA_LAYERS",
            "RESOURCE_PREFIX",
            "AWS_ACCOUNT_ID",
        ):
            assert worker_env.get(key) == api_env.get(key), f"{key} differs from the API"

    def test_it_shares_the_domain_layer(self, template):
        assert (
            _by_name(template, WORKER_FUNCTION_NAME)["Layers"] == _api_function(template)["Layers"]
        )


class TestItExistsForTheTimeout:
    def test_the_worker_outlasts_the_api_gateway_cap(self, template):
        # 300s vs the API function's 35s. Anything at or under the cap would leave
        # the half-provisioned create this path was built to fix.
        timeout = _by_name(template, WORKER_FUNCTION_NAME)["Timeout"]
        assert timeout == 300, timeout
        assert timeout > _api_function(template)["Timeout"]


class TestItIsDiscoverable:
    def test_the_arn_is_published_to_ssm(self, template):
        # A seeder fires this by ARN. Reading it from SSM avoids a cross-stack
        # dependency on this stack for a function name.
        params = template.find_resources("AWS::SSM::Parameter")
        names = [p.get("Properties", {}).get("Name", "") for p in params.values()]
        assert "/ml2/dev/connectors/provisioning-worker-arn" in names
