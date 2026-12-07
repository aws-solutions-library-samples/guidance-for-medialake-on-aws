"""The Indexes Service must assume the `vectors` FGAC role, not `search`.

Regression test for a wiring bug that every static signal missed.

`IndexServiceStack` predates the vector plane and read its OpenSearch identity
from the `search` category's SSM parameter. After the vector plane landed, the
Indexes Service owned `vec-osm-*` — but kept assuming `search`, which by
deliberate design holds READ-ONLY access to `vec-osm-*-read`.

Nothing caught it:

* `cdk synth` passes — the SSM lookup is well-formed either way.
* the deploy passes — all 42 stacks reach UPDATE_COMPLETE.
* every vector-plane route answers correctly, because a route or index READ is
  served from DynamoDB and never touches OpenSearch.

Only a vector WRITE reaches the cluster, so the failure surfaced on a live
Marengo pipeline run, after the embedding had been generated and paid for:

    AuthorizationException(403, 'security_exception',
      'no permissions for [indices:data/write/delete/byquery] and
       User [name=arn:...:role/<prefix>-dev-DataPlaneStack-OpenSearchPlatformCategoryRo-<search>]')

The role name in that error is the only clue that the wrong category was in use,
and it appears in a Lambda log rather than an API response.

This test asserts the SSM path the stack reads, which is the one place the
choice of category is expressed.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment, assertions

from constants import OpenSearch as OsConst
from constants import SSMPaths
from constants import Vectors as VectorsConst

RESOURCE_PREFIX = "ml2"
ENVIRONMENT = "dev"


def _ssm_lookup_paths(template: assertions.Template) -> set[str]:
    """Every SSM parameter path the synthesized stack resolves at deploy time.

    CDK renders `value_for_string_parameter` as a template Parameter of type
    `AWS::SSM::Parameter::Value<String>` whose Default is the path, so the set of
    paths is readable straight off the template.
    """
    body = template.to_json()
    paths: set[str] = set()
    for parameter in (body.get("Parameters") or {}).values():
        if "SSM" not in str(parameter.get("Type", "")):
            continue
        default = parameter.get("Default")
        if isinstance(default, str):
            paths.add(default)
    # Some lookups are inlined into resource properties rather than parameters.
    serialized = json.dumps(body)
    for category in (VectorsConst.CATEGORY_VECTORS, OsConst.CATEGORY_SEARCH):
        candidate = SSMPaths.opensearch_category_role_arn(RESOURCE_PREFIX, ENVIRONMENT, category)
        if candidate in serialized:
            paths.add(candidate)
    return paths


@pytest.fixture(scope="module")
def lookup_paths() -> set[str]:
    from stacks.index_service_stack import IndexServiceStack, IndexServiceStackProps

    stack = IndexServiceStack(
        App(),
        "IdxRoleStack",
        props=IndexServiceStackProps(
            environment=ENVIRONMENT,
            resource_prefix=RESOURCE_PREFIX,
            event_bus_name=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return _ssm_lookup_paths(assertions.Template.from_stack(stack))


class TestTheIndexesServiceOpenSearchIdentity:
    def test_it_reads_the_vectors_category_role(self, lookup_paths) -> None:
        expected = SSMPaths.opensearch_category_role_arn(
            RESOURCE_PREFIX, ENVIRONMENT, VectorsConst.CATEGORY_VECTORS
        )
        assert expected in lookup_paths, (
            f"IndexServiceStack must resolve {expected!r} — the vectors FGAC role. "
            f"Resolved instead: {sorted(lookup_paths)}"
        )

    def test_it_no_longer_reads_the_search_category_role(self, lookup_paths) -> None:
        """`search` is read-only on `vec-osm-*-read` on purpose.

        Assuming it makes every vector write a 403 that no static check can see.
        """
        stale = SSMPaths.opensearch_category_role_arn(
            RESOURCE_PREFIX, ENVIRONMENT, OsConst.CATEGORY_SEARCH
        )
        assert stale not in lookup_paths, (
            f"IndexServiceStack still resolves the SEARCH category role ({stale!r}); "
            "vector writes will fail with security_exception on delete/byquery"
        )
