"""Index bodies must reach the provisioner as JSON strings, not as a property tree.

This is the regression test for a failure that every local suite missed and a
real deploy caught immediately. CloudFormation coerces every scalar in a custom
resource's `ResourceProperties` to a string, recursively. A `knn_vector` field's
`method.parameters` are strictly Integer-typed in OpenSearch, so the vector
indexes failed creation with:

    mapper_parsing_exception: Failed to parse mapping [_doc]: Validation Failed:
    1: value is not an instance of Integer for Integer parameter [ef_construction].
    2: value is not an instance of Integer for Integer parameter [m].

Nothing local caught it because every test built the body in Python, where the
ints were never stringified — the corruption happens inside CloudFormation,
between synth and the Lambda. Asserting on the SYNTHESIZED TEMPLATE is what
closes that gap: the body has to be a `str` there, because a `str` is the only
thing CloudFormation cannot reinterpret.
"""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from constants import Vectors as VectorsConst
from constructs.data.search_platform import (
    OpenSearchCategory,
    OpenSearchPlatform,
    OpenSearchPlatformProps,
)

TEST_ENVIRONMENT = "test"
TEST_RESOURCE_PREFIX = "ml2"

_real_from_asset = lambda_.Code.from_asset


def _patched_from_asset(path, **kwargs):
    """The provisioner entry path is relative to the repo root, not to `infra/`."""
    if os.path.exists(path):
        return _real_from_asset(path, **kwargs)
    return lambda_.Code.from_inline("# stub for testing")


@pytest.fixture(scope="module")
def provisioner_properties() -> dict:
    """The finalized ProvisionerCR properties, as CloudFormation will receive them."""
    with patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset):
        app = App()
        stack = Stack(
            app, "TypesStack", env=Environment(account="123456789012", region="us-east-1")
        )
        vpc = ec2.Vpc(stack, "Vpc")

        platform = OpenSearchPlatform(
            stack,
            "SP",
            props=OpenSearchPlatformProps(
                vpc=vpc,
                opensearch_sg=ec2.SecurityGroup(stack, "OsSg", vpc=vpc),
                lambda_sg=ec2.SecurityGroup(stack, "LambdaSg", vpc=vpc),
                kms_key=kms.Key(stack, "Key"),
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        # Register the real vector category so the real k-NN bodies are exercised.
        platform.register_category(
            OpenSearchCategory(
                name="vectors",
                index_patterns=["vec-osm-*"],
                allowed_actions=["read", "write"],
                indices=list(VectorsConst.OPENSEARCH_INDICES),
            )
        )
        platform.finalize()

        template = Template.from_stack(stack)

    resources = template.find_resources("AWS::CloudFormation::CustomResource")
    assert resources, "no custom resource synthesized — the harness is wrong, not the code"
    for resource in resources.values():
        props = resource["Properties"]
        if "provisioner_revision" in props:
            return props
    pytest.fail("no ProvisionerCR found among the synthesized custom resources")


class TestIndexBodiesAreSerialized:
    def test_no_index_ships_a_nested_body(self, provisioner_properties) -> None:
        """`body` is the shape CloudFormation corrupts. It must not be emitted."""
        for index in provisioner_properties["indices"]:
            assert "body" not in index, (
                f"{index.get('name')}: still ships a nested `body`; CloudFormation will "
                "stringify its scalars and a knn_vector mapping will fail to parse"
            )

    def test_every_body_is_a_json_string(self, provisioner_properties) -> None:
        for index in provisioner_properties["indices"]:
            if "body_json" not in index:
                continue  # a bare {"name": ...} entry, which is legitimate
            assert isinstance(index["body_json"], str), (
                f"{index.get('name')}: body_json is {type(index['body_json'])}, not str — "
                "only a string survives CloudFormation's property coercion intact"
            )
            json.loads(index["body_json"])  # must be parseable, or the provisioner throws

    def test_hnsw_parameters_survive_as_integers(self, provisioner_properties) -> None:
        """The exact values whose stringification broke the deploy."""
        vector_entries = [
            index
            for index in provisioner_properties["indices"]
            if str(index.get("name", "")).startswith("vec-osm-")
        ]
        assert vector_entries, "no vec-osm-* indexes in the payload — nothing being asserted"

        for index in vector_entries:
            body = json.loads(index["body_json"])
            embedding = body["mappings"]["properties"]["embedding"]

            assert isinstance(embedding["dimension"], int), (
                f"{index['name']}: dimension is not an int"
            )
            parameters = embedding["method"]["parameters"]
            for key, value in parameters.items():
                assert isinstance(value, int) and not isinstance(value, bool), (
                    f"{index['name']}: HNSW parameter {key}={value!r} is "
                    f"{type(value).__name__}, not int — this is the mapper_parsing_exception"
                )

    def test_index_knn_stays_a_real_boolean(self, provisioner_properties) -> None:
        """`index.knn` is what makes the field searchable at all. CloudFormation
        would render it "true"; OpenSearch accepts that for a setting, but the
        JSON string means we never have to rely on that leniency."""
        for index in provisioner_properties["indices"]:
            if not str(index.get("name", "")).startswith("vec-osm-"):
                continue
            body = json.loads(index["body_json"])
            assert body["settings"]["index"]["knn"] is True, f"{index['name']}: index.knn not True"

    def test_meta_geometry_is_comparable_to_the_declaration(self, provisioner_properties) -> None:
        """`_meta` is the plane's only geometry drift detector, and it rides inside
        the same body. If it arrived stringified, the check would be comparing
        "512" to 512 and would report drift on a correct index — or, worse, be
        written stringified at creation and then agree with itself forever."""
        by_name = {
            f"vec-osm-{d['ordinal']:04d}-r{d.get('revision', 1):03d}": d
            for d in VectorsConst.DECLARATIONS
            if d["backend"] == "opensearch"
        }
        for index in provisioner_properties["indices"]:
            name = str(index.get("name", ""))
            if not name.startswith("vec-osm-"):
                continue
            meta = json.loads(index["body_json"])["mappings"]["_meta"]
            declaration = by_name[name]
            assert meta["dimension"] == declaration["geometry"]["dimension"]
            assert isinstance(meta["dimension"], int)


@pytest.fixture(scope="module")
def entity_vector_properties() -> dict:
    """ProvisionerCR properties with the entities-vectors k-NN TEMPLATE registered."""
    from constants import OpenSearch as OsConst

    with patch.object(lambda_.Code, "from_asset", side_effect=_patched_from_asset):
        app = App()
        stack = Stack(
            app, "TemplateTypesStack", env=Environment(account="123456789012", region="us-east-1")
        )
        vpc = ec2.Vpc(stack, "Vpc")
        platform = OpenSearchPlatform(
            stack,
            "SP",
            props=OpenSearchPlatformProps(
                vpc=vpc,
                opensearch_sg=ec2.SecurityGroup(stack, "OsSg", vpc=vpc),
                lambda_sg=ec2.SecurityGroup(stack, "LambdaSg", vpc=vpc),
                kms_key=kms.Key(stack, "Key"),
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        platform.register_category(
            OpenSearchCategory(
                name="entities",
                index_patterns=["entities-*"],
                allowed_actions=["read", "write"],
                index_templates=[
                    {
                        "name": OsConst.ENTITY_VECTORS_INDEX_TEMPLATE,
                        "body": OsConst.ENTITY_VECTORS_TEMPLATE_BODY,
                    }
                ],
            )
        )
        platform.finalize()
        template = Template.from_stack(stack)

    for resource in template.find_resources("AWS::CloudFormation::CustomResource").values():
        if "provisioner_revision" in resource["Properties"]:
            return resource["Properties"]
    pytest.fail("no ProvisionerCR found")


class TestTemplateBodiesAreSerialized:
    """The same coercion broke the first k-NN index TEMPLATE on a real deploy:

    RequestError(400, 'illegal_argument_exception', 'composable template
    [entities-vectors-template] template after composition is invalid')
    """

    def test_no_template_ships_a_nested_body(self, entity_vector_properties) -> None:
        for template in entity_vector_properties["templates"]:
            assert "body" not in template, f"{template.get('name')}: nested `body` shipped"
            assert isinstance(template["body_json"], str)

    def test_entity_vector_template_keeps_integer_geometry(self, entity_vector_properties) -> None:
        from constants import OpenSearch as OsConst

        (entry,) = [
            t
            for t in entity_vector_properties["templates"]
            if t["name"] == OsConst.ENTITY_VECTORS_INDEX_TEMPLATE
        ]
        body = json.loads(entry["body_json"])
        field = body["template"]["mappings"]["properties"]["embedding"]
        assert field["dimension"] == 1024 and isinstance(field["dimension"], int)
        params = field["method"]["parameters"]
        assert all(type(v) is int for v in params.values()), params
        assert body["template"]["settings"]["index"]["knn"] is True
        assert isinstance(body["priority"], int)
