"""Synthesized IAM role counts stay within a ceiling.

The app used to synthesize 497 ``AWS::IAM::Role`` resources. Almost none of them
were written by hand: CDK constructs mint one role per instance, so a construct that
is repeated — a CodeBuild project per layer variant, a ``cr.Provider`` per custom
resource, a trigger per build, an API deployment trigger per stack — multiplies
roles silently. A single dev deployment came close to half the default 1,000-roles
per-account quota before any user created a pipeline or connector (those mint roles
at runtime too).

The consolidation shares one role or provider per stack for those patterns. This
test keeps it that way: it synthesizes the real app and fails when

* the total grows past :data:`TOTAL_CEILING`, or
* a pattern that is now shared per stack starts appearing more than once per stack
  (that is how a regression looks: someone stops passing the shared role), or
* a stack exceeds its ceiling in :data:`STACK_CEILINGS`.

Raising a ceiling is fine when a new role is genuinely needed — say why in the
commit. ``scripts/iam_role_inventory.py`` shows where every role comes from.
"""

from __future__ import annotations

import collections
import json
import re

import pytest

from tests._app_synth import shared_app_assembly

#: 238 after the second round (dev config). Headroom for normal growth.
#: +2 for asset downloads: the Downloads API role and the download-workers role. Kept
#: as two rather than one shared class because the user-facing API must not hold the
#: workers' bucket writes, ``s3:RestoreObject`` or assets-table writes.
#: +2 for segment downloads: the MediaConvert render role (writes only the downloads
#: bucket), and the download worker and sweep on their own roles instead of one
#: shared class, because submitting a clip needs iam:PassRole.
#: +1 for the download cutter (stills, crops, pages), which carries ffmpeg.
#: +6 for ModelRuntimeStack: the shared SageMaker
#: async execution role, the deploy_model worker, the read-only modelctl-api and the
#: home-location writer (four distinct permission sets: the worker passes the exec role
#: and creates SageMaker resources, the API must not write, the writer touches one
#: item), plus the stack's shared provider-framework role and the artifact bucket's
#: auto-delete provider role, both CDK per-stack singletons.
#: +6 more for ModelRuntimeStack's build path: the role manager (the only
#: role allowed to create the per-run ephemeral CodeBuild roles), the build resolver and
#: the build finalizer (which must hold no IAM permissions, so they cannot share the
#: manager's role), the static image-build role (ECR push only, no artifact or secret
#: access), the staging project's logs-only placeholder role (CodeBuild requires one;
#: the real permissions arrive per run through serviceRoleOverride) and the
#: modelctl-build state machine role.
#: -12 for task 1.9: AudioModelsStack is deleted, and
#: with it the 12 roles it synthesized with the dev config (four endpoint execution
#: roles, three scalable-target roles, the artifact build's CodeBuild role, the shared
#: trigger's handler, poller and waiter state machine roles, and the stack's shared
#: provider-framework role). Measured: 270 before, 258 after.
#: -13 net for task 4.4: OnnxRuntimeStack and IntentRouterStack are deleted, and
#: task 4.3 added the lambda-container execution role. Measured: 247.
#: +2 for task 5.2a: the preflight finalizer and the modelctl-preflight state machine role.
#: +3 for task 7.2: the location worker, the status verifier and the
#: location manager, each an exact role under the location-home boundary. The manager must be
#: its own role (it is the principal every location trusts); the worker and verifier hold
#: disjoint grants (the verifier writes no bus policy and assumes nothing).
#: +1 for task 8.5: the transfer broker, an exact-name role because
#: every location's foundation admits it by name on its modelctl-io bucket and key; it cannot
#: share a class without giving that class cross-account writes into every location.
#: +15 for the Agent Fabric merge (2026-11-07): its workers (stream dispatcher,
#: outbox relay, expiry, resume, delegation, health, pricing, prompt projection,
#: deprovision, gateway interceptor, sync, seeder) each keep their own role, because
#: their grants differ (an interceptor role must not hold the seeder's table writes),
#: and main's invocation tiers add the projector, archiver and archive reader.
#: +7 for MCP client access: the OAuth front's own Lambda (McpAccessStack, its own KMS
#: and SSM grants) and the UIStack custom resource that registers callbacks on the
#: Cognito clients (cognito-idp:Describe/UpdateUserPoolClient on exactly those clients).
#: Neither can share a role without widening another function's grants.
#: +2 for the Lambda version publisher, one per stack with a provisioned-concurrency
#: function (ApiStack's authorizer, SearchServiceStack's search API on dev config). Its
#: role holds lambda:PublishVersion on exactly those functions, which no other role
#: in the stack should hold.
#: +8 measured when main was merged into the live-source line a second time (main's
#: 284 is this line's base): ConnectorServiceStack's two EventBridge Scheduler roles
#: (connector sync and tick schedules), the
#: connector settings migration stack (3 roles; since removed, see below),
#: PlatformConsoleServiceStack's post-deploy check
#: role, and the webhooks ingress role that replaced a LambdaFactory role (net 0); less
#: the asset-service upload-cleanup function this line retired (-1).
#: +2 for the Transaction Search wait: its isComplete poller (only
#: xray:GetTraceSegmentDestination; the onEvent role holds the IAM, CloudTrail and
#: Application Signals grants the poller must not) and the Provider's waiter state
#: machine role, which CDK creates for every async Provider.
#: Both together: 284 + 8 + 2.
#: +2 for the warm media and assets APIs: provisioned concurrency on those two
#: functions gives AssetServiceStack the Lambda version publisher (lambda:PublishVersion
#: on exactly those functions) and the shared custom-resource provider framework role
#: that publisher runs under, which this stack had not needed before.
#: +27 for EventsV2 consumers: one subscriber delivery role per stack that moved
#: its app-bus consumers to subscribers (``constructs.data.app_bus``), 24 stacks
#: including the agents fabric-workers nested stack. A subscriber's RoleArn must be
#: in its own account and the role trusts only events.amazonaws.com; one per stack,
#: scoped to that stack's own queues and functions, is the fewest that keeps each
#: stack's targets out of the others' reach. Three more for the stacks with a second
#: kind of consumer: ConnectorServiceStack and DataPlaneStack (AWS service events
#: through the bus's event sources, connector S3 events) and PipelinesServiceStack
#: (the trigger delivery role, which also trusts scheduler.amazonaws.com).
#: Merged with main: 296 + 27 = 323.
#: +1 (324): ConnectorServiceStack's first custom resource (the managed intake connector
#: seed, moved there from UploadsServiceStack so that only the connectors domain writes
#: its table) brings that stack's shared provider framework role.
#: Merge of main into feat/runtime-models-huggingface, measured on the merged assembly:
#: main's roles, minus the 24 of the three stacks this branch deletes (AudioModelsStack 12,
#: IntentRouterStack 6, OnnxRuntimeStack 6), plus ModelRuntimeStack's 20 (its 19 and the
#: EventsV2 subscriber delivery role its location-replan consumer brings), plus one each in
#: ConfigServiceStack and ModelsServiceStack where both sides added a role. 313.
#: +1 (325): the pipeline-state erasure worker in PipelinesServiceStack, on its own
#: role because it holds Scan and BatchWriteItem on the trigger-state table and
#: DeleteObject on the pipeline-state/ prefix, which no other worker may hold.
#: +1 (326): the Entity Service API's own role (EntityServiceStack), replacing the
#: imported DataPlaneStack NeptuneReadRole as its execution role. That role carried no
#: medialake:service-ids (the per-stack tag loop tags only the roles a stack creates),
#: so every run verification the API made was refused. The NeptuneReadRole stays for
#: the identity resolution worker.
#: +1 (315): the entity cursor key rotation function (feat/entity-provenance-everywhere).
#: Its role holds secretsmanager rotation actions on that one secret, which the entity
#: API and worker roles must not hold.
#: +1: ConfigServiceStack's satellite event forwarding role.
#: Same-account satellite forwarding rules need a target role EventBridge can
#: assume; the manager role trusts only Lambda and Step Functions, and passing it to
#: events.amazonaws.com would hand EventBridge the manager's IAM and Lambda grants.
#: 314 on this branch plus that one: 315.
#: +1: ConnectorServiceStack's sync intake role, the execution role every
#: per-sync intake Lambda is created on. One shared role instead of one per sync: it
#: may only send to the sync work queue, update the sync job row and write its logs,
#: so the engine (which creates the functions) never holds those grants' scope for
#: anything else, and no role is created at runtime.
#: +1: ConnectorServiceStack's sync retry worker. It invokes itself to continue
#: a run past its timeout, and lambda:InvokeFunction may not sit on the shared
#: connector-sync role (every function on it would gain it).
#: +1: AssetServiceStack's storage-tier sweep. It HEADs objects on
#: connector buckets (the downloads read ceiling) and writes the assets table; the shared
#: asset-event-workers class must not gain the connector-bucket read, and the download roles
#: must not gain its request-row writes, so it is its own role.
#: 315 plus the storage-tier sweep, sync intake and sync retry: 318.
#: +1: TenantsServiceStack's activate_tenant worker. It updates the tenant CONFIG row on
#: ContentIndexReconciled; the tenants API role holds member, invitation and Cognito
#: grants the worker must not. 319.
#: +2: the connector sync scheduler role (EventBridge Scheduler may invoke only the sync
#: engine, so lambda:InvokeFunction stays off the shared connector-sync role) and the
#: connector settings migration role (scans the connectors table, drives the worker). 321.
#: This line adds 14 on top of main's ceiling: the pipeline-state erasure worker, the
#: Entity Service API's own role, the identity proposals and review apply workers (each
#: holds grants no other entities role may hold) and the live-source roles. 335.
#: Measured at e27f1de6a2: main synthesizes 332 roles, 3 under that ceiling; the lines
#: below count from 332.
#: +6: CollectionsServiceStack, one role per function instead of one shared search role
#: (design: Infrastructure). Six OpenSearch category roles (api, indexer, path rewrite,
#: saved match, purge, erasure; DataPlaneStack) replace the one ``collections`` role (+5),
#: and in the stack the relay and the lifecycle consumer get their own default roles and
#: Scheduler gets a delivery role while the cleanup and purge sweep roles are gone (+1). 338.
#: +2: Search's saved-match workers (the registrar on the table stream and the
#: re-registrar on content-index reconcile runs), one OpenSearch category role each. 340.
#: +2: Auth's access projection, in AuthApiServiceStack. The consumer function's own role
#: (the only role that may write the ``authz-projection`` table, so it cannot share another
#: function's) and the stack's one EventsV2 delivery role for its queue. 342.
#: +1: Search's saved-match worker (document events to hits and misses), one OpenSearch
#: category role. 343.
#: +1: the WebSocket access-revocation function, in WebsocketTransportStack. It consumes
#: its own queue and deletes subscription rows, which the shared route role must not hold,
#: and it reads the projection without being able to write it. Its queue's delivery role is
#: the stack's one EventsV2 role, already counted. 344.
#: +1: Search's saved-match backfill worker, one read-only OpenSearch category role on the
#: content read aliases (it holds no grant the registrar, re-registrar or match worker may
#: hold). 345.
#: +1: Auth's tenant-erasure worker for the ``authz-projection`` table, on its own role: it is
#: the only one that may delete from the table and query its tenant index, which the
#: projection consumer (write only) and the readers (get only) must not gain. 346.
#: +1: Search's saved-match tenant-erasure worker, one OpenSearch category role. It is the only
#: identity that may delete ``saved-matches_*`` indexes (``indices:admin/delete``, which the
#: registrars hold no part of) and the only one that may delete match-state rows. Its queue's
#: delivery role is the stack's one EventsV2 role, already counted. 347.
#: +2: merge of main, tenant erasure for assets and notifications (the connectors worker
#: shares the API role and adds none). Measured by synthesis after the merge: 349.
#: +2: the Permissions and Config tenant-erasure workers, each on its own role: each may
#: sweep and delete only its own table, which the domain's API and workers must not gain
#: through a shared role. 351.
#: +2: the connectors sync-job eraser and the Entities indexer, each on its own role. The
#: eraser is the only identity that may delete sync-job rows (the connectors API role, which
#: the tenant erasure worker shares, only queues work and updates job rows). The indexer is
#: the only Entities worker that may delete an entity row (the search sequence of an entity
#: that is gone), which the shared entities category role must not hold. 353.
#: +2: merge of main's Box connector work: the integration token refresh scheduler
#: (IntegrationServiceStack) and the connectors' integration authorization worker
#: (ConnectorServiceStack), each on its own role (main alone: 336, up from the 334 counted
#: above). Expected 355; confirm by synthesis.
#: -3 when the service identity migration stack was removed (its migration role, provider
#: framework role and provider waiter state machine role): 355 - 3 = 352, confirmed by synthesis.
#: -3 again when the connector settings migration stack was removed (same three roles):
#: 352 - 3 = 349.
#: +2: Prompts v3 adds the ``prompt-maintenance`` class (bindings projection + purge: catalog
#: read/write, no executions access) and the prompt outbox sweep worker's role:
#: 349 + 2 = 351. The ceiling is an upper bound: the app as this test synthesizes it has 341
#: roles.
TOTAL_CEILING = 351

#: Logical-ID patterns of roles that must exist at most once per stack now.
AT_MOST_ONE_PER_STACK: dict[str, str] = {
    "custom-resource provider framework role": r"^SharedCrProviderFrameworkRole",
    "layer-build CodeBuild role": r"^SharedLayerBuildRole",
    "API deployment handler role": r"DeployFnServiceRole",
    "LogRetention singleton": r"^LogRetention",
    "EventsV2 subscriber delivery role": r"^EventsV2SubscriberDeliveryRole",
}

#: Patterns that must not appear at all any more: each was one role per construct.
FORBIDDEN: dict[str, str] = {
    # cr.Provider minting its own framework role — use CustomResourceProvider, or
    # pass provider_framework_role_handle() to cr.Provider.
    "per-provider framework role": r"Providerframework(onEvent|isComplete|onTimeout)ServiceRole",
    # A CodeBuildTriggerConstruct with its own Lambda instead of the shared provider:
    # each construct instance lives under "<id>BuildTrigger…" or "<id>Trigger…" and
    # its handler under "…Handler". The shared ones are SharedCodeBuildTrigger*.
    "per-build trigger handler role": (
        r"^(?!SharedCodeBuildTrigger)[A-Za-z0-9]*Trigger(Poll)?HandlerServiceRole"
    ),
}


#: Stacks whose ceilings guard the consolidated patterns specifically.
STACK_CEILINGS: dict[str, int] = {
    "LayerBuildStack": 8,  # was 110
    "PipelineNodeBuildStack": 8,  # was 28
    # was 6, now also hosts the shared API deployment provider; +1 the version
    # publisher for the warm authorizer's live alias.
    "ApiStack": 7,
    # was 11; +2 segment downloads (render role, worker/sweep split), +1 cutter; +1 the
    # review-decision worker, on its own role so the other asset event workers do not
    # gain Reviews-table reads; +1 for the warm media and assets APIs, which add two
    # roles (the version publisher for their live aliases and the shared provider
    # framework role it runs under) to a stack that synthesized 9; +1 EventsV2
    # subscriber delivery role (main); +1 the storage-tier sweep (main, see TOTAL_CEILING).
    # +1 the trash-purge worker, on its own role: it holds derived-bucket DeleteObject
    # and ListBucket, which the shared asset event workers must not gain.
    # +1 the tenant-erasure worker, on its own role: it scans the assets tables and holds
    # derived- and downloads-bucket DeleteObject by tenant prefix, which no shared asset
    # worker role may gain (and the derived bucket exempts it by role name).
    "AssetServiceStack": 15,
    "NotificationsStack": 5,  # was 8
    # was 20; +1 = the trigger delivery role that EventsV2 subscribers and Scheduler
    # schedules assume to SendMessage to pipe-* queues. Assumed by service principals,
    # so it cannot share a Lambda execution role without widening that role's trust.
    # +1 EventsV2 subscriber delivery role (app-bus consumers), beside the trigger
    # delivery role above, which also trusts scheduler.amazonaws.com.
    # +1 the pipeline-state erasure worker (delete grants on the state table and the
    # pipeline-state/ overflow prefix that no other role in the stack may hold).
    "PipelinesServiceStack": 17,
    # exec, worker, API, home writer, provider framework, auto-delete, plus the
    # role manager, build resolver, build finalizer, image-build role, staging placeholder
    # role and the modelctl-build state machine role, and the
    # lambda-container execution role, the preflight finalizer and the
    # modelctl-preflight state machine role.
    # +3 location worker, verifier and manager; +1 replicator
    # +1 EventsV2 subscriber delivery role (the location-replan app-bus consumer)
    "ModelRuntimeStack": 20,
}

#: A shared Lambda execution role holds the union of its members' grants, so it must
#: never hold a capability one member needs and the others must not get. Mirrors the
#: rules in constructs/compute/shared_function_role.py.
PRIVILEGED_ACTION = re.compile(
    r"^(iam|sts|lambda|secretsmanager|cognito-idp|rekognition|bedrock|bedrock-agentcore|"
    r"sagemaker|aws-marketplace|scheduler|verifiedpermissions|ecs|glue|athena|s3tables|"
    r"transcribe|s3vectors|es):"
)


_TEMPLATES: dict[str, dict] = {}
#: Stack -> its template's Parameters (an SSM-imported role ARN is one of these).
_PARAMETERS: dict[str, dict] = {}


@pytest.fixture(scope="module")
def roles(tmp_path_factory) -> list[tuple[str, str]]:
    """(stack short name, role logical id) for every role in a full app synth.

    A subprocess for the same reason as ``test_ssm_deploy_order``: ``app.py`` changes
    cwd at import and synthesizes at module scope.
    """
    del tmp_path_factory  # the assembly is synthesized once per run, see tests/_app_synth.py
    outdir = shared_app_assembly()

    found = []
    _TEMPLATES.clear()
    _PARAMETERS.clear()
    for template in outdir.glob("*.template.json"):
        stack = template.name[: -len(".template.json")].split("-", 2)[-1]
        body = json.loads(template.read_text())
        resources = body.get("Resources", {})
        _TEMPLATES[stack] = resources
        _PARAMETERS[stack] = body.get("Parameters", {})
        found += [(stack, lid) for lid, r in resources.items() if r["Type"] == "AWS::IAM::Role"]
    assert found, "synth produced no IAM roles — the assembly is not what this test expects"
    return found


def test_total_role_count_stays_under_the_ceiling(roles):
    assert len(roles) <= TOTAL_CEILING, (
        f"{len(roles)} IAM roles synthesized (ceiling {TOTAL_CEILING}). "
        "Run scripts/iam_role_inventory.py on the assembly to see which construct added them."
    )


@pytest.mark.parametrize("label,pattern", sorted(AT_MOST_ONE_PER_STACK.items()))
def test_shared_roles_exist_at_most_once_per_stack(roles, label, pattern):
    per_stack = collections.Counter(stack for stack, lid in roles if re.search(pattern, lid))
    over = {stack: n for stack, n in per_stack.items() if n > 1}
    assert not over, f"{label}: more than one per stack: {over}"


@pytest.mark.parametrize("label,pattern", sorted(FORBIDDEN.items()))
def test_per_construct_roles_do_not_come_back(roles, label, pattern):
    offenders = sorted(f"{stack}/{lid}" for stack, lid in roles if re.search(pattern, lid))
    assert not offenders, f"{label} reappeared: {offenders}"


def test_at_most_one_trigger_handler_role_per_stack_and_mode(roles):
    """Shared CodeBuild trigger: one handler (+ one poller) per stack per waiting mode."""
    per = collections.Counter(
        (stack, m.group(1))
        for stack, lid in roles
        if (m := re.match(r"^SharedCodeBuildTrigger([A-Za-z]+\d+)(Poll)?Handler", lid))
        and not m.group(2)
    )
    over = {k: n for k, n in per.items() if n > 1}
    assert not over, over


@pytest.mark.parametrize("stack,ceiling", sorted(STACK_CEILINGS.items()))
def test_consolidated_stacks_stay_under_their_ceiling(roles, stack, ceiling):
    count = sum(1 for s, _ in roles if s == stack)
    assert count, f"no roles found for {stack}; was it renamed?"
    assert count <= ceiling, f"{stack} synthesizes {count} IAM roles (ceiling {ceiling})"


def _actions_on(resources: dict, role_id: str) -> set[str]:
    actions: set[str] = set()
    for r in resources.values():
        if r["Type"] != "AWS::IAM::Policy":
            continue
        if not any(
            isinstance(x, dict) and x.get("Ref") == role_id for x in r["Properties"]["Roles"]
        ):
            continue
        for statement in r["Properties"]["PolicyDocument"]["Statement"]:
            a = statement["Action"]
            actions.update(a if isinstance(a, list) else [a])
    return actions


def test_shared_function_roles_hold_no_privileged_capability(roles):
    """A permission class must not hand iam/sts/lambda/secrets/... to its members."""
    shared = [(stack, lid) for stack, lid in roles if lid.startswith("SharedFnRole")]
    assert shared, "expected permission-class roles in the synth"
    offenders = {
        f"{stack}/{lid}": sorted(
            a for a in _actions_on(_TEMPLATES[stack], lid) if PRIVILEGED_ACTION.match(a)
        )
        for stack, lid in shared
    }
    offenders = {k: v for k, v in offenders.items() if v}
    assert not offenders, offenders


def test_permission_classes_have_more_than_one_member(roles):
    """A class with one function is a role with a misleading name."""
    single = []
    for stack, lid in roles:
        if not lid.startswith("SharedFnRole"):
            continue
        users = [
            fid
            for fid, r in _TEMPLATES[stack].items()
            if r["Type"] == "AWS::Lambda::Function"
            and r["Properties"].get("Role", {}).get("Fn::GetAtt", [None])[0] == lid
        ]
        if len(users) < 2:
            single.append(f"{stack}/{lid}")
    assert not single, single


# -- Signed service callers carry a service identity ---------------------------------
#
# Here rather than in a module of its own because it reads the same full-app synth.
#
# A Lambda that calls a platform route presents a signed service identity, which the
# custom authorizer reads from its role's ``medialake:service-ids`` tag
# (``caller_binding.binding_from_tags``). A role without the tag is refused (401) on
# every call. The entities API ran on DataPlaneStack's untagged NeptuneReadRole, so
# every run verification was refused and every pipeline-made entity was stamped
# unverified, with no contributions and no lineage, while the writes still succeeded.

_SERVICE_IDS_TAG = "medialake:service-ids"
_PLATFORM_API_ENV = "PLATFORM_API_BASE_URL"


def _role_tags(resource: dict) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in resource.get("Properties", {}).get("Tags") or []}


def _ssm_role_sources() -> dict[str, tuple[str, str]]:
    """SSM parameter name -> (stack, role logical id) for every role ARN published to SSM."""
    out: dict[str, tuple[str, str]] = {}
    for stack, resources in _TEMPLATES.items():
        for r in resources.values():
            if r["Type"] != "AWS::SSM::Parameter":
                continue
            name = r["Properties"].get("Name")
            value = r["Properties"].get("Value")
            if not isinstance(name, str) or not isinstance(value, dict):
                continue
            target = value.get("Fn::GetAtt") or [None, None]
            if target[1] == "Arn" and resources.get(target[0], {}).get("Type") == "AWS::IAM::Role":
                out[name] = (stack, target[0])
    return out


def _refs(value) -> list[str]:
    """Every ``Ref`` target inside an intrinsic (an imported ARN is a Join over one)."""
    if isinstance(value, dict):
        if set(value) == {"Ref"}:
            return [value["Ref"]]
        return [r for v in value.values() for r in _refs(v)]
    if isinstance(value, list):
        return [r for v in value for r in _refs(v)]
    return []


def _resolve_role(stack: str, role_prop) -> tuple[str, str] | None:
    """(stack, role logical id) of a function's role, following an SSM-imported ARN."""
    resources = _TEMPLATES[stack]
    if isinstance(role_prop, dict) and "Fn::GetAtt" in role_prop:
        lid = role_prop["Fn::GetAtt"][0]
        if resources.get(lid, {}).get("Type") == "AWS::IAM::Role":
            return stack, lid
        return None
    sources = _ssm_role_sources()
    for ref in _refs(role_prop):
        param = _PARAMETERS.get(stack, {}).get(ref) or {}
        source = sources.get(str(param.get("Default") or ""))
        if source is not None:
            return source
    return None


def _policy_names_role(role_entries: list, role_prop) -> bool:
    """Whether a policy's ``Roles`` names the function's role (created or SSM-imported)."""
    if isinstance(role_prop, dict) and "Fn::GetAtt" in role_prop:
        return {"Ref": role_prop["Fn::GetAtt"][0]} in role_entries
    needles = [json.dumps({"Ref": ref}) for ref in _refs(role_prop) if not ref.startswith("AWS::")]
    return any(n in json.dumps(x) for n in needles for x in role_entries)


def _calls_platform_routes(stack: str, function: dict) -> bool:
    """PLATFORM_API_BASE_URL in its environment, or execute-api:Invoke on its role."""
    env = (function["Properties"].get("Environment") or {}).get("Variables") or {}
    if _PLATFORM_API_ENV in env:
        return True
    role_prop = function["Properties"].get("Role")
    for r in _TEMPLATES[stack].values():
        if r["Type"] != "AWS::IAM::Policy":
            continue
        if not _policy_names_role(r["Properties"].get("Roles") or [], role_prop):
            continue
        for statement in r["Properties"]["PolicyDocument"]["Statement"]:
            a = statement["Action"]
            if "execute-api:Invoke" in (a if isinstance(a, list) else [a]):
                return True
    return False


def test_every_signed_service_caller_runs_on_a_role_with_service_ids(roles):
    del roles  # the fixture fills _TEMPLATES and _PARAMETERS
    unbound: list[str] = []
    checked = 0
    for stack, resources in _TEMPLATES.items():
        for fid, function in resources.items():
            if function["Type"] != "AWS::Lambda::Function":
                continue
            if not _calls_platform_routes(stack, function):
                continue
            checked += 1
            source = _resolve_role(stack, function["Properties"].get("Role"))
            if source is None:
                unbound.append(f"{stack}/{fid}: its role cannot be traced to a created role")
                continue
            role_stack, role_id = source
            if _SERVICE_IDS_TAG not in _role_tags(_TEMPLATES[role_stack][role_id]):
                unbound.append(
                    f"{stack}/{fid}: role {role_stack}/{role_id} has no {_SERVICE_IDS_TAG}"
                )
    assert checked > 20, f"only {checked} platform callers found; the scan is not seeing them"
    assert not unbound, (
        "Lambdas that call platform routes on a role the authorizer cannot bind (every "
        "signed call is refused with 401):\n" + "\n".join(sorted(unbound))
    )
