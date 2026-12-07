"""A warm (provisioned-concurrency) Lambda publishes a version only when it changed.

``fn.current_version`` named its ``AWS::Lambda::Version`` with a hash that, for a
layer imported by ARN, includes CDK's process-global ``Runtime.ALL`` list. Every
``custom_resources.Provider`` anywhere in the app appends a runtime to that list,
so adding one unrelated Provider moved the version id of an unchanged function and
the upgrade failed with "A version for this Lambda function exists". These tests
pin the replacement: a ``Custom::LambdaPublishedVersion`` whose inputs are only the
function's own properties.
"""

from __future__ import annotations

import json
from pathlib import Path

from aws_cdk import App, Environment, Stack, assertions
from aws_cdk import aws_lambda as lambda_
from aws_cdk import custom_resources as cr

from constructs import PythonLambdaConstruct, PythonLambdaProps

_ENV = Environment(account="123456789012", region="us-east-1")

#: The real app's feature flags. ``@aws-cdk/aws-lambda:recognizeLayerVersion`` is
#: what put the layers (and so ``Runtime.ALL``) into the version hash; a bare
#: ``App()`` leaves it off and could not reproduce the incident.
_CDK_CONTEXT = json.loads((Path(__file__).resolve().parents[4] / "cdk.json").read_text())["context"]


def _app() -> App:
    return App(context=dict(_CDK_CONTEXT))


def _warm(stack: Stack, construct_id: str = "Warm", *, name: str = "warm", env_value="a"):
    return PythonLambdaConstruct(
        stack,
        construct_id,
        props=PythonLambdaProps(
            function_name=name,
            code=lambda_.Code.from_inline("# stub"),
            environment="dev",
            metrics_namespace="MediaLake",
            resource_prefix="ml",
            environment_variables={"X": env_value},
            provisioned_concurrent_executions=1,
        ),
    )


def _template(extra_provider: bool, env_value: str = "a") -> dict:
    """The warm stack, optionally beside another stack holding one unrelated Provider.

    The extra Provider mirrors e690cb3e8, which added one Provider in another stack and
    changed nothing in the warm function.
    """
    app = _app()
    warm = Stack(app, "Warm", env=_ENV)
    _warm(warm, env_value=env_value)
    if extra_provider:
        other = Stack(app, "Other", env=_ENV)
        fn = lambda_.Function(
            other,
            "Fn",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.handler",
            code=lambda_.Code.from_inline("def handler(e, c): return {}"),
        )
        cr.Provider(other, "P", on_event_handler=fn)
    return assertions.Template.from_stack(warm).to_json()


def _of_type(template: dict, cfn_type: str) -> dict:
    return {k: v for k, v in template["Resources"].items() if v["Type"] == cfn_type}


def _alias(template: dict) -> dict:
    (alias,) = _of_type(template, "AWS::Lambda::Alias").values()
    return alias


def _alias_target(template: dict) -> str:
    return _alias(template)["Properties"]["FunctionVersion"]["Fn::GetAtt"][0]


def test_an_unrelated_provider_does_not_move_the_warm_version():
    before = _template(extra_provider=False)
    after = _template(extra_provider=True)

    # Precondition: the function itself is byte-identical, as it was in the incident.
    assert _of_type(before, "AWS::Lambda::Function") == _of_type(after, "AWS::Lambda::Function")

    target_before, target_after = _alias_target(before), _alias_target(after)
    assert target_before == target_after
    for key in ("Type", "Properties"):
        assert before["Resources"][target_before][key] == after["Resources"][target_after][key]


def _published(template: dict) -> tuple[str, dict]:
    (item,) = _of_type(template, "Custom::LambdaPublishedVersion").items()
    return item


def test_a_config_change_changes_the_digest():
    _, a = _published(_template(extra_provider=False, env_value="a"))
    _, b = _published(_template(extra_provider=False, env_value="b"))
    assert a["Properties"]["ConfigurationDigest"] != b["Properties"]["ConfigurationDigest"]


def test_deploy_time_inputs_carry_the_ssm_layer_refs():
    _, resource = _published(_template(extra_provider=False))
    inputs = resource["Properties"]["DeployTimeInputs"]
    assert all(isinstance(leaf, dict) and len(leaf) == 1 for leaf in inputs), inputs
    refs = [leaf["Ref"] for leaf in inputs if "Ref" in leaf]
    assert any(r.startswith("SsmParameterValue") and "sharedutilities" in r for r in refs), refs


def test_no_lambda_version_resource_and_alias_targets_the_custom_resource():
    template = _template(extra_provider=False)
    assert _of_type(template, "AWS::Lambda::Version") == {}
    logical_id, resource = _published(template)
    alias = _alias(template)["Properties"]
    assert alias["FunctionVersion"] == {"Fn::GetAtt": [logical_id, "Version"]}
    assert alias["ProvisionedConcurrencyConfig"] == {"ProvisionedConcurrentExecutions": 1}
    assert resource["DeletionPolicy"] == "Retain"


def test_one_publisher_per_stack():
    app = _app()
    stack = Stack(app, "Warm", env=_ENV)
    _warm(stack, "One", name="one")
    _warm(stack, "Two", name="two")
    template = assertions.Template.from_stack(stack).to_json()

    publishers = [
        fn
        for fn in _of_type(template, "AWS::Lambda::Function").values()
        if fn["Properties"].get("FunctionName", "").startswith("ml-dev-version-publisher-")
    ]
    assert len(publishers) == 1
    assert len(_of_type(template, "Custom::LambdaPublishedVersion")) == 2

    granted: set[str] = set()
    for policy in _of_type(template, "AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = statement["Action"]
            if "lambda:PublishVersion" in actions:
                assert sorted(actions) == [
                    "lambda:GetFunctionConfiguration",
                    "lambda:PublishVersion",
                ]
                resources = statement["Resource"]
                for arn in resources if isinstance(resources, list) else [resources]:
                    granted.add(arn["Fn::GetAtt"][0])
    warm_ids = {
        k
        for k, fn in _of_type(template, "AWS::Lambda::Function").items()
        if fn["Properties"].get("FunctionName") in ("ml-dev-one", "ml-dev-two")
    }
    assert granted == warm_ids


def test_late_add_environment_reaches_the_digest():
    def digest(late: bool) -> str:
        app = _app()
        stack = Stack(app, "Warm", env=_ENV)
        warm = _warm(stack)
        if late:
            warm.add_environment("Y", "1")
        template = assertions.Template.from_stack(stack).to_json()
        return _published(template)[1]["Properties"]["ConfigurationDigest"]

    assert digest(False) != digest(True)


def test_the_not_versioned_set_names_real_function_properties():
    # Everything outside NOT_VERSIONED is fingerprinted, so a property CDK adds later
    # is covered by default. This pins that the exclusions themselves are real.
    from constructs.compute.published_version import NOT_VERSIONED

    stack = Stack(_app(), "Probe")
    fn = lambda_.Function(
        stack,
        "Fn",
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="index.handler",
        code=lambda_.Code.from_inline("x"),
    )
    names = set(fn.node.default_child._cfn_property_names)  # noqa: SLF001
    assert NOT_VERSIONED.issubset(names)


def test_a_cross_stack_reference_becomes_an_import():
    from aws_cdk import aws_dynamodb as dynamodb

    app = _app()
    data = Stack(app, "Data", env=_ENV)
    table = dynamodb.Table(
        data, "T", partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING)
    )
    stack = Stack(app, "Warm", env=_ENV)
    warm = _warm(stack)
    warm.add_environment("TABLE", table.table_arn)
    template = assertions.Template.from_stack(stack).to_json()

    inputs = _published(template)[1]["Properties"]["DeployTimeInputs"]
    local = set(template["Resources"]) | set(template.get("Parameters", {}))
    for leaf in inputs:
        if "Ref" in leaf:
            assert leaf["Ref"] in local or leaf["Ref"].startswith("AWS::"), leaf
        if "Fn::GetAtt" in leaf:
            assert leaf["Fn::GetAtt"][0] in local, leaf
    assert any("Fn::ImportValue" in leaf for leaf in inputs), inputs


def test_unprovisioned_function_has_no_custom_resource():
    stack = Stack(_app(), "Cold", env=_ENV)
    PythonLambdaConstruct(
        stack,
        "Cold",
        props=PythonLambdaProps(
            function_name="cold",
            code=lambda_.Code.from_inline("# stub"),
            environment="dev",
            metrics_namespace="MediaLake",
            resource_prefix="ml",
        ),
    )
    template = assertions.Template.from_stack(stack).to_json()
    assert _of_type(template, "Custom::LambdaPublishedVersion") == {}
    assert _of_type(template, "AWS::Lambda::Alias") == {}
