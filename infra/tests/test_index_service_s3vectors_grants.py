"""Every S3 Vectors API the Indexes Service calls must be in its IAM grant.

Regression test for a gap that four static signals missed and a live pipeline
found, after the embedding had been generated and paid for.

`IndexServiceStack` granted its API function `PutVectors`, `GetVectors`,
`ListVectors`, `DeleteVectors` and `GetIndex` — but not `QueryVectors`, the
similarity search behind `POST /v1/indexes/vector-routes/{alias}/query`. That is
a distinct IAM action from the get-by-key `GetVectors`, so:

* `cdk synth` passes — the policy is well-formed either way.
* the deploy passes — every stack reaches UPDATE_COMPLETE.
* every WRITE to an S3 Vectors index succeeds, because `PutVectors` was granted.
  The native-diarization run wrote 15 voiceprints into `vec-s3-0010` and reported
  success.
* every OpenSearch-backed route keeps answering queries, because those never
  touch the `s3vectors` API at all.

So the only thing that can surface it is a query against an s3_vector-backed
route, and until `audio-speaker-segment` shipped no route was both s3_vector-
backed and queried. It failed as:

    User:...role/<prefix>-dev-...-IndexesApiFu-... is not authorized to perform:
    s3vectors:QueryVectors on resource: ...index/vec-s3-0010 because no
    identity-based policy allows the s3vectors:QueryVectors action

WHY THIS TEST DERIVES THE ACTION SET RATHER THAN LISTING IT

A test that pinned the six actions would have been written from the same
enumeration that omitted the seventh, and would have passed. So the expectation
is read from the code that makes the calls: every `client.<verb>(` inside
`vector_store.py`'s S3 Vectors functions becomes the IAM action of the same name.
Adding a new `s3vectors` call without granting it therefore fails the build here,
rather than in a pipeline run against a live index.

"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions

RESOURCE_PREFIX = "ml2"
ENVIRONMENT = "dev"

_VECTOR_STORE = (
    Path(__file__).resolve().parents[2]
    / "backend"
    / "src"
    / "indexes"
    / "infra"
    / "vector_store.py"
)

#: The S3 Vectors functions in `vector_store.py`. Named by prefix because that is
#: the module's own convention for "this talks to s3vectors" — its OpenSearch
#: siblings (`_os_*`) call `client.bulk`/`client.search`, which are not IAM actions
#: and must not be swept in.
_S3V_FUNCTION_PREFIX = "_s3v_"

#: boto3 verbs that are not IAM actions on their own.
_NOT_AN_ACTION = frozenset({"close", "get_paginator", "can_paginate", "meta"})


def _pascal(snake: str) -> str:
    """``query_vectors`` → ``QueryVectors``, boto3's own mapping to the API name."""
    return "".join(part.title() for part in snake.split("_"))


def _s3vectors_calls_in_the_backend() -> set[str]:
    """IAM actions implied by the `client.<verb>(` calls in the S3 Vectors paths.

    Parsed with `ast` rather than a regex over the whole file so an OpenSearch
    function's `client.search(...)` cannot be mistaken for an S3 Vectors action.
    """
    tree = ast.parse(_VECTOR_STORE.read_text(encoding="utf-8"))
    actions: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if not node.name.startswith(_S3V_FUNCTION_PREFIX):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            func = inner.func
            if not isinstance(func, ast.Attribute):
                continue
            value = func.value
            # `client.put_vectors(...)` / `_s3v_client.put_vectors(...)`.
            if not isinstance(value, ast.Name) or "client" not in value.id.lower():
                continue
            if func.attr in _NOT_AN_ACTION or func.attr.startswith("_"):
                continue
            actions.add(_pascal(func.attr))
    return actions


@pytest.fixture(scope="module")
def api_function_s3vectors_actions() -> set[str]:
    """Every `s3vectors:*` action the synthesized API function's role may perform.

    Read off the template rather than the construct so the assertion is about what
    would actually be deployed. The API function is identified by the statement's
    `Sid`, which is set explicitly for exactly this kind of addressing.
    """
    from stacks.index_service_stack import IndexServiceStack, IndexServiceStackProps

    stack = IndexServiceStack(
        App(),
        "IdxS3VectorsGrantStack",
        props=IndexServiceStackProps(
            environment=ENVIRONMENT,
            resource_prefix=RESOURCE_PREFIX,
            event_bus_name=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    template = assertions.Template.from_stack(stack)

    granted: set[str] = set()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        document = policy.get("Properties", {}).get("PolicyDocument", {})
        for statement in document.get("Statement", []) or []:
            if statement.get("Sid") != "S3VectorsDataPlane":
                continue
            if statement.get("Effect") not in (None, "Allow"):
                continue
            raw = statement.get("Action") or []
            for action in [raw] if isinstance(raw, str) else raw:
                if isinstance(action, str) and action.startswith("s3vectors:"):
                    granted.add(action.split(":", 1)[1])
    return granted


class TestTheS3VectorsDataPlaneGrant:
    def test_the_backend_calls_are_discoverable_at_all(self) -> None:
        """Guard the guard.

        If `vector_store.py` is renamed or its S3 Vectors helpers stop matching
        `_s3v_*`, the derivation would silently yield an empty set and every
        assertion below would pass vacuously.
        """
        calls = _s3vectors_calls_in_the_backend()
        assert calls, (
            f"no `client.<verb>(` calls found in {_S3V_FUNCTION_PREFIX}* functions of "
            f"{_VECTOR_STORE}; this test can no longer see what the backend calls"
        )

    def test_the_statement_exists(self, api_function_s3vectors_actions) -> None:
        assert api_function_s3vectors_actions, (
            "no Allow statement with Sid 'S3VectorsDataPlane' grants any s3vectors "
            "action; the Indexes API cannot reach an S3 Vectors index at all"
        )

    def test_every_call_the_backend_makes_is_granted(self, api_function_s3vectors_actions) -> None:
        missing = _s3vectors_calls_in_the_backend() - api_function_s3vectors_actions
        assert not missing, (
            f"the Indexes API calls s3vectors {sorted(missing)} but its "
            f"'S3VectorsDataPlane' statement does not grant them. Every such call "
            f"fails at runtime with an AccessDenied naming the action — and only on "
            f"an s3_vector-backed route, so no OpenSearch-backed route and no write "
            f"path will show it. Granted: {sorted(api_function_s3vectors_actions)}"
        )

    def test_query_vectors_specifically_is_granted(self, api_function_s3vectors_actions) -> None:
        """Named explicitly because this is the one that was missing.

        `QueryVectors` is the ONLY action a similarity search needs and it is not
        implied by `GetVectors`. Kept as its own case so the regression is legible
        in the test name if the derivation above is ever narrowed.
        """
        assert "QueryVectors" in api_function_s3vectors_actions, (
            "s3vectors:QueryVectors is not granted; every vector query against an "
            "s3_vector-backed route (e.g. 'audio-speaker-segment' → vec-s3-0010) "
            "returns 403 while writes to the same index succeed"
        )

    def test_it_is_scoped_to_the_index_subresource_not_only_the_bucket(self) -> None:
        """Vector-level actions authorize on the `/index/*` sub-resource.

        With only the bucket ARN, the denial names the bucket and reads like a
        bucket-policy problem.
        """
        from stacks.index_service_stack import IndexServiceStack, IndexServiceStackProps

        stack = IndexServiceStack(
            App(),
            "IdxS3VectorsScopeStack",
            props=IndexServiceStackProps(
                environment=ENVIRONMENT,
                resource_prefix=RESOURCE_PREFIX,
                event_bus_name=f"{RESOURCE_PREFIX}-{ENVIRONMENT}-events",
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        body = assertions.Template.from_stack(stack).to_json()

        resources: list[str] = []
        for policy in body.get("Resources", {}).values():
            if policy.get("Type") != "AWS::IAM::Policy":
                continue
            document = policy.get("Properties", {}).get("PolicyDocument", {})
            for statement in document.get("Statement", []) or []:
                if statement.get("Sid") != "S3VectorsDataPlane":
                    continue
                raw = statement.get("Resource") or []
                for entry in [raw] if not isinstance(raw, list) else raw:
                    resources.append(str(entry))

        assert resources, "the S3VectorsDataPlane statement has no Resource entries"
        assert any(re.search(r"/index/\*", entry) for entry in resources), (
            "the S3VectorsDataPlane statement does not include the '/index/*' "
            f"sub-resource; vector-level actions authorize on the index, not the "
            f"bucket. Resources: {resources}"
        )
