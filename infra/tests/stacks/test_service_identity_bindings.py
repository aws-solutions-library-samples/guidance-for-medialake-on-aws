"""Every service id a caller names is one a role can be bound to — and is seeded.

The custom authorizer no longer trusts ``X-Source-Service`` (signed service identity). It verifies the caller's IAM role from the signed identity proof, reads which
service ids the role is bound to (``ServiceIdentity`` role tags, or the provisioners'
``ManagedBy`` tags for pipeline and connector roles), and accepts the header only as a
CHOICE among those ids. So three tables have to agree, and nothing else makes them:

* the ids callers name in code (``X-Source-Service`` / ``source_service=``);
* the ids roles are bound to (``ServiceIdentity.BY_STACK`` plus the two provisioned
  bindings, ``pipeline-node`` and ``connector-worker``);
* the ``SERVICE#{id}`` records ``ApiStack`` seeds (each id's capability ceiling).

A caller naming an unbound id is refused on every call; a bound id with no record is a
principal with no capabilities. Both used to be invisible until a request failed live —
three S3 connector versions named ``connector-service``, which no role carries and no
record seeds.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions

from constants import ServiceIdentity
from stacks.api_stack import ApiStack, ApiStackProps
from tests.stacks.test_service_registry_identity import _flatten, _registry

REPO = Path(__file__).resolve().parents[3]

#: Bound by the provisioners' role tags, not by ``BY_STACK`` (caller_binding.py):
#: pipeline node roles, connector Worker roles, the tenant trigger role, and a pipeline
#: role tagged ``ResourceType=live-source-pipeline-role`` (also ``live-source-node``).
PROVISIONED_BINDINGS = frozenset(
    {"pipeline-node", "connector-worker", "pipeline-trigger", "live-source-node"}
)

#: Published connector versions whose Worker names an id nothing binds. They could not
#: call the API before the signed identity either (``connector-service`` was never
#: seeded), their code is pinned in every Worker running them, and they are superseded
#: by 3.x (which the service-identity migration upgrades). Listed so the guard keeps
#: catching NEW unbound callers; this set may only shrink. Empty since the repository
#: keeps one S3 connector (3.7.0 and later): the 1.0.0, 1.1.0 and 2.0.0 sources that
#: named ``connector-service`` are gone.
KNOWN_UNBOUND_PUBLISHED: dict[str, frozenset[str]] = {}


#: Matches of the scan that name no caller: ``CostFact.source_service`` (and the module
#: docstring's usage example) attributes a cost fact to the domain that produced it; it is
#: never sent as ``X-Source-Service``. Main's Agent Fabric added them.
NOT_CALLERS = {
    "agents": frozenset(
        {
            "backend/src/agents/domain/ingest_effects.py",
            "backend/src/agents/domain/run_facts.py",
        }
    ),
    "agents-runtime": frozenset({"layers/shared-utilities/python/shared_utilities/cost.py"}),
}


def _unexempted(service_id: str, files: set[str]) -> list[str]:
    return sorted(
        set(files)
        - KNOWN_UNBOUND_PUBLISHED.get(service_id, frozenset())
        - NOT_CALLERS.get(service_id, frozenset())
    )


#: A literal service id named by a caller: the header, a ``source_service=`` keyword,
#: or a module constant whose name says it holds one.
_CALLER_ID = re.compile(
    r"""(?:X-Source-Service['"]?\s*[:,]\s*|source_service\s*=\s*|SOURCE_SERVICE(?!_HEADER)[A-Z_]*\s*(?::\s*str\s*)?=\s*)['"]([A-Za-z][A-Za-z0-9-]+)['"]"""
)
#: Records seeded outside ApiStack's registry. None since the interface-agent seeder
#: (which wrote the retired ``agents-runtime`` record) was deleted.
_OTHER_SEEDERS: tuple[str, ...] = ()
_SEEDED_PK = re.compile(r"""["']PK["']\s*:\s*["']SERVICE#([a-z][a-z0-9-]+)["']""")
#: Where callers live. Tests, fixtures and the authorizer itself (which names the
#: provisioned bindings) are excluded; frozen TAMS connectors are scanned like the rest.
_SCAN = ("backend/src", "layers", "infra/custom_resources", "extensions")
_SKIP = re.compile(
    r"(/tests?/|/__tests__/|test_[^/]*\.py$|\.test\.(ts|mjs)$|/node_modules/|"
    r"backend/src/auth/custom_authorizer/)"
)
#: Receivers that compare the AUTHENTICATED principal against an id (they name a
#: caller they accept, not an id they send). Each still has to be a bound id.
_SUFFIXES = (".py", ".ts", ".mjs")


def _normalize(value: str) -> str:
    """The authorizer's own normalisation: ``CollectionsService`` → ``collections-service``."""
    kebab = re.sub(r"([A-Z])", r"-\1", value.strip()).lower().lstrip("-")
    kebab = re.sub(r"[^a-z0-9-]", "-", kebab)
    return re.sub(r"-+", "-", kebab).strip("-")


def _caller_ids() -> dict[str, set[str]]:
    files = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", *_SCAN],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    found: dict[str, set[str]] = {}
    for rel in files:
        if not rel.endswith(_SUFFIXES) or _SKIP.search(rel):
            continue
        path = REPO / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in _CALLER_ID.finditer(text):
            service_id = _normalize(match.group(1))
            if service_id == "x-source-service":  # a header-name constant, not an id
                continue
            found.setdefault(service_id, set()).add(rel)
    return found


def _bound_ids() -> set[str]:
    ids = {sid for ids in ServiceIdentity.BY_STACK.values() for sid in ids}
    # Single roles bound narrower than their stack (e.g. the media Lambda's
    # ``media-service``), tagged on the role itself.
    ids |= {sid for ids in ServiceIdentity.BY_ROLE.values() for sid in ids}
    # Carried by every role of a stack that deploys after the API (the flag read).
    ids.add(ServiceIdentity.RELEASE_FLAGS_READER)
    return ids | PROVISIONED_BINDINGS


@pytest.fixture(scope="module")
def caller_ids() -> dict[str, set[str]]:
    return _caller_ids()


@pytest.fixture(scope="module")
def api_template() -> assertions.Template:
    stack = ApiStack(
        App(),
        "BindingsApiStack",
        props=ApiStackProps(
            environment="dev",
            resource_prefix="ml2",
            deploy_api=True,
            use_custom_authorizer=True,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


@pytest.fixture(scope="module")
def seeded(api_template) -> dict[str, list[str]]:
    records = _registry(api_template)
    for rel in _OTHER_SEEDERS:
        for service_id in _SEEDED_PK.findall((REPO / rel).read_text(encoding="utf-8")):
            records.setdefault(service_id, ["<seeded by " + rel + ">"])
    return records


def test_the_scan_finds_the_callers(caller_ids):
    """Guards the guard: a regex that matched nothing would pass everything below."""
    assert {"reviews-service", "models-api", "agents-run-contract"} <= set(caller_ids)


def test_every_named_id_is_one_some_role_is_bound_to(caller_ids):
    unbound = {
        sid: _unexempted(sid, files)
        for sid, files in caller_ids.items()
        if sid not in _bound_ids() and _unexempted(sid, files)
    }
    assert not unbound, (
        "these service ids are named by callers but no role is bound to them, so the "
        f"authorizer refuses every such call: {unbound}"
    )


def test_every_bound_id_has_a_seeded_record(seeded):
    missing = sorted(_bound_ids() - set(seeded))
    assert not missing, (
        f"bound service ids with no SERVICE# record (no capabilities at all): {missing}"
    )


def test_every_named_id_has_a_seeded_record(caller_ids, seeded):
    missing = {
        sid: _unexempted(sid, files)
        for sid, files in caller_ids.items()
        if sid not in seeded and _unexempted(sid, files)
    }
    assert not missing, f"service ids named by callers with no SERVICE# record: {missing}"


def test_the_published_exemptions_are_still_real(caller_ids):
    """An exemption whose file no longer names the id is stale: drop it."""
    stale = {
        sid: sorted(files - caller_ids.get(sid, set()))
        for sid, files in {**KNOWN_UNBOUND_PUBLISHED, **NOT_CALLERS}.items()
        if files - caller_ids.get(sid, set())
    }
    assert not stale, stale


def _seeded_items(template) -> dict[str, dict]:
    """Every seeded ``SERVICE#{id}`` DynamoDB item, keyed by service id."""
    import json

    items: dict[str, dict] = {}
    for resource in template.find_resources("Custom::AWS").values():
        create = _flatten(resource["Properties"].get("Create"))
        if not isinstance(create, str):
            continue
        try:
            payload = json.loads(create)
        except (TypeError, ValueError):
            continue
        item = (payload.get("parameters") or {}).get("Item") or {}
        pk = ((item.get("PK") or {}).get("S")) or ""
        if pk.startswith("SERVICE#"):
            items[pk.removeprefix("SERVICE#")] = item
    return items


def test_every_seeded_record_requires_a_signed_identity(api_template):
    """No record may opt a service out of the identity proof, and none names a role:
    who may act as a service is the role's TAGS, verified per call."""
    items = _seeded_items(api_template)
    assert items, "no SERVICE# records found in the synthesized ApiStack"
    not_required = sorted(
        sid
        for sid, item in items.items()
        if (item.get("requireSignedIdentity") or {}).get("BOOL") is not True
    )
    assert not not_required, not_required
    with_role = sorted(sid for sid, item in items.items() if "roleArn" in item)
    assert not with_role, with_role


def test_the_agentcore_runtime_roles_are_bound_to_the_run_contract():
    """Both AgentCore runtimes post a run's C2 context and events as
    ``agents-run-contract``. Their roles are AgentsServiceStack's (the LangGraph
    runtime's in a NESTED stack), and the per-stack tag must reach them: a role
    without it is refused once the deployment enforces signed identity."""
    from aws_cdk import NestedStack, Stack, Tags
    from aws_cdk import aws_iam as iam

    assert "agents-run-contract" in ServiceIdentity.ids_for_stack("AgentsServiceStack")
    assert "agents-runtime" not in ServiceIdentity.ids_for_stack("AgentsServiceStack")

    # The same tag call infra/app.py makes per stack, on a stack whose nested stack
    # holds a role: CDK tag aspects traverse nested stacks.
    class AgentsServiceStack(Stack):
        pass

    app = App()
    stack = AgentsServiceStack(app, "Agents")
    nested = NestedStack(stack, "LangGraphRuntime")
    iam.Role(
        nested, "RuntimeRole", assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com")
    )
    Tags.of(stack).add(
        ServiceIdentity.SERVICE_IDS_TAG,
        ServiceIdentity.tag_value(ServiceIdentity.ids_for_stack(type(stack).__name__)),
        include_resource_types=["AWS::IAM::Role"],
    )
    [role] = assertions.Template.from_stack(nested).find_resources("AWS::IAM::Role").values()
    tags = {t["Key"]: t["Value"] for t in role["Properties"]["Tags"]}
    assert "agents-run-contract" in tags[ServiceIdentity.SERVICE_IDS_TAG].split()


def test_identity_review_apply_is_bound_to_the_entities_stack_and_reads_reviews_only(seeded):
    """person-faces the apply worker's role (an EntityServiceStack role) carries the
    ``entities-identity-review-apply`` tag value, and its ceiling is ``reviews:read``."""
    assert "entities-identity-review-apply" in ServiceIdentity.BY_STACK["EntityServiceStack"]
    assert seeded["entities-identity-review-apply"] == ["reviews:read"]
