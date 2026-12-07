"""Property-based tests for S3VectorStore construct.

The construct DERIVES its indexes from the canonical vector-plane declarations
(``backend/src/indexes/infra/vector_mappings.SYSTEM_VECTOR_INDEXES``), so these
tests assert the derivation is faithful and total rather than pinning literal
names: every ``s3_vector``-backed declaration becomes exactly one
``AWS::S3Vectors::Index`` with that declaration's geometry, and nothing else
appears in the template.

That is the property worth holding. Pinning literal names — which this file used
to do — restates the declarations in a second place, so the two can disagree and
the test passes while the deployed geometry is wrong.

"""

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk.assertions import Template
from hypothesis import given, settings
from hypothesis import strategies as st

from constants import Vectors as VectorsConst
from constructs.data.s3_vector_store import S3VectorStore, S3VectorStoreProps


def _create_stack(environment: str) -> Stack:
    """Create a standalone CDK stack containing S3VectorStore for testing."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    stack = Stack(app, f"TestStack-{environment}", env=env)
    S3VectorStore(
        stack,
        "S3VectorStore",
        props=S3VectorStoreProps(
            environment=environment,
            resource_prefix="mlake",
            removal_policy=RemovalPolicy.DESTROY,
        ),
    )
    return stack


class TestS3VectorStoreCreatesResources:
    """S3VectorStore creates the bucket and one index per s3_vector declaration."""

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_creates_exactly_one_vector_bucket(self, environment: str):
        """For any environment, the construct creates exactly one VectorBucket."""
        stack = _create_stack(environment)
        template = Template.from_stack(stack)

        template.resource_count_is("AWS::S3Vectors::VectorBucket", 1)

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_index_count_matches_the_declaration_count(self, environment: str):
        """One CfnIndex per s3_vector-backed declaration, and no others.

        Asserted as an exact count, not a lower bound: an extra index is a resource
        nothing resolves to (it costs money and holds a deletable-bucket lock), and
        a hand-written block that outlived its declaration is precisely what the
        loop replaced.
        """
        stack = _create_stack(environment)
        template = Template.from_stack(stack)

        template.resource_count_is("AWS::S3Vectors::Index", len(VectorsConst.S3_VECTOR_INDICES))

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_every_declaration_is_synthesized_with_its_own_geometry(self, environment: str):
        """Each declaration's name, dimension and metric reach the template together.

        Matched as one combined property set per declaration rather than three
        independent counts. A width and a metric that are individually present but
        attached to different indexes is the failure that matters: a vector of the
        wrong width is rejected outright at write time, and the geometry of an S3
        Vectors index cannot be changed after creation.
        """
        stack = _create_stack(environment)
        template = Template.from_stack(stack)

        for spec in VectorsConst.S3_VECTOR_INDICES:
            found = template.find_resources(
                "AWS::S3Vectors::Index",
                {
                    "Properties": {
                        "IndexName": spec["index_name"],
                        "Dimension": spec["dimension"],
                        "DistanceMetric": spec["distance_metric"],
                        "DataType": spec["data_type"],
                    }
                },
            )
            assert len(found) == 1, (
                f"env={environment} {spec['slug']}: expected exactly one "
                f"{spec['index_name']} at dimension {spec['dimension']} / "
                f"{spec['distance_metric']}, got {len(found)}"
            )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_index_names_carry_the_sweeper_visible_prefix(self, environment: str):
        """Every index name starts with ``vec-s3-``.

        The runtime-resource sweeper's IAM, the FGAC patterns and the
        ``cicd/medialake-cleanup.yaml`` backstop all match on the plane's prefix, so
        a name outside it is invisible to all three — the index survives
        ``cdk destroy`` and keeps billing.
        """
        stack = _create_stack(environment)
        template = Template.from_stack(stack)

        names = [
            r["Properties"]["IndexName"]
            for r in template.find_resources("AWS::S3Vectors::Index").values()
        ]
        assert names, f"env={environment}: no S3 vector indexes synthesized at all"
        offenders = [n for n in names if not n.startswith("vec-s3-")]
        assert not offenders, f"env={environment}: names outside the plane prefix: {offenders}"

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_every_index_depends_on_the_bucket(self, environment: str):
        """No index is created before the bucket that holds it.

        CloudFormation infers no dependency from the bucket NAME being passed as a
        string (the construct passes the name rather than ``.ref``, because ``.ref``
        returns the ARN), so the ordering has to be explicit or the deploy races.
        """
        stack = _create_stack(environment)
        template = Template.from_stack(stack)

        buckets = list(template.find_resources("AWS::S3Vectors::VectorBucket"))
        indexes = template.find_resources("AWS::S3Vectors::Index")
        for logical_id, resource in indexes.items():
            depends = resource.get("DependsOn") or []
            if isinstance(depends, str):
                depends = [depends]
            assert any(b in depends for b in buckets), (
                f"env={environment} {logical_id}: no DependsOn the vector bucket (got {depends!r})"
            )


class TestExtraIndices:
    """an index that is not a vector-plane declaration (the voice
    registry's route-less cluster index) is created only when passed explicitly."""

    def test_an_extra_index_is_created_with_its_geometry_and_the_bucket_dependency(self):
        from constants import IdentityFeatures

        app = App()
        stack = Stack(
            app, "TestStack-extra", env=Environment(account="123456789012", region="us-east-1")
        )
        S3VectorStore(
            stack,
            "S3VectorStore",
            props=S3VectorStoreProps(
                environment="dev",
                resource_prefix="mlake",
                extra_indices=(IdentityFeatures.VOICE_CLUSTER_INDEX_SPEC,),
            ),
        )
        template = Template.from_stack(stack)
        template.resource_count_is("AWS::S3Vectors::Index", len(VectorsConst.S3_VECTOR_INDICES) + 1)
        template.has_resource_properties(
            "AWS::S3Vectors::Index",
            {
                "IndexName": "vec-s3-voice-cluster",
                "Dimension": 256,
                "DistanceMetric": "cosine",
                "DataType": "float32",
            },
        )
        indexes = template.find_resources("AWS::S3Vectors::Index")
        cluster = next(
            v for v in indexes.values() if v["Properties"]["IndexName"] == "vec-s3-voice-cluster"
        )
        assert cluster.get("DependsOn")
