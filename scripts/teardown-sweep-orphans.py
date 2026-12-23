#!/usr/bin/env python3
"""Sweep what ``cdk destroy`` leaves behind, then prove the environment is empty.

``cdk destroy --all`` removes what CloudFormation owns. Two classes survive it:

* **Runtime-created resources.** Application code creates per-pipeline Lambdas, queues,
  roles, rules and state machines at RUN time, so no stack owns them. They are recorded
  in each service table's ``RuntimeResourceRegistry``, and the DeprovisionStack sweeper
  is what deletes them — see ``AGENTS.md``. **This script is the fallback for when that
  sweeper did not run or failed**, not a replacement for it: if it finds a lot, the
  interesting question is why the sweeper did not.
* **Retained resources.** Log groups and SSM parameters outlive their stack, and a
  versioned bucket cannot be deleted while it holds versions.

Deployments made by a version that has the residue hooks (``teardown_start`` in the
DeprovisionStack, ``teardown_end`` and ``deploy_start`` in the PreDeploymentValidationStack,
see the operations runbook) clean up WAF, CloudFront, ACM, edge SSM, KMS aliases, the EventsV2
bus, S3 Tables/Vectors and platform buckets themselves. **This script is the fallback for
deployments from older versions** that do not have those hooks.

Default is a DRY RUN. Nothing is deleted without ``--apply``.

Five lessons are encoded here because each one cost a failed teardown:

1. **Log groups are matched by CONTAINS, not by prefix.** Sweeping
   ``/aws/lambda/<prefix>-dev``, ``/ml2/dev`` and ``/aws/codebuild/<prefix>-dev`` missed
   ``/aws/apigateway/<prefix>-dev-notifications-ws-access``, and the next deploy failed
   three times with ``AWS::EarlyValidation::ResourceExistenceCheck``. Two names do not
   contain ``{prefix}-{env}`` at all: AgentCore runtime log groups use underscores
   (``/aws/bedrock-agentcore/runtimes/{prefix}_{env}_...``), and the REST API access log
   group is ``/aws/apigateway/{prefix}-access-logs-{env}``. API Gateway re-creates the
   latter until its stage is gone, so it is swept only once the ApiStack is.
2. **An EventBridge rule on a CUSTOM bus needs its bus name.** A bus-less
   ``delete_rule`` addresses the *default* bus, returns ``ResourceNotFoundException``,
   and the rule survives — then the custom bus cannot be deleted and DataPlaneStack
   fails with ``DELETE_FAILED``. The bus name lives in the registry row's ``extra``.
   Targets must also be removed before the rule.
3. **A rule filter by pipeline prefix is not enough.** ``<prefix>-dev-pipe-rule-*`` is the
   obvious pattern, but the connector service creates ``<prefix>-dev-connector-*-rule`` the
   same way. Measured on one environment: 14 pipeline rules and 2 connector rules. One
   rule left behind is enough to block the bus, so this reads the REGISTRY rather than
   guessing a pattern.
4. **A state machine with a running execution does not go away.** Its delete only marks
   it ``DELETING`` until the execution ends, so ``--verify`` kept reporting it. Running
   executions are stopped first.
5. **EventsV2 is invisible to the classic APIs.** Runtime subscribers (pipeline
   triggers, connector routes) and the V2 bus itself are listed only by the
   ``eventbridgev2`` client, and Scheduler schedules only by ``scheduler``; ``--verify``
   counted neither.

4. **Deployment-wide model resources are ``PLATFORM`` rows.** The SageMaker models,
   endpoint configs, endpoints, scaling targets and alarms in ``models-runtime`` are
   owned by the reserved ``PLATFORM`` tenant (``PK = TENANT#PLATFORM``), not by any
   real tenant, and an endpoint bills per instance-hour until it is deleted. They are
   swept from the snapshot in the sweeper's order — alarms, scaling target, endpoint
   (waited on), endpoint config, model — before the IAM roles a model names, and
   ``--verify`` counts what is left of them. SageMaker reports a missing resource as
   ``ValidationException: Could not find ...``, not a NotFound code, and that has to
   read as "already gone".

The registry can only be read while the service tables still exist, i.e. BEFORE the
destroy. Snapshot it first and pass the file with ``--registry``:

    python scripts/teardown-sweep-orphans.py --profile <p> --snapshot-registry reg.json
    # cdk destroy --all --force ...
    python scripts/teardown-sweep-orphans.py --profile <p> --registry reg.json
    python scripts/teardown-sweep-orphans.py --profile <p> --registry reg.json --apply
    python scripts/teardown-sweep-orphans.py --profile <p> --verify

``--profile`` is REQUIRED and never defaulted. A sweep that silently fell back to the
``default`` profile would delete another account's resources, which is the single worst
thing this script could do.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from typing import Any

try:
    import boto3
    from botocore.exceptions import ClientError, UnknownServiceError
except ImportError:  # pragma: no cover
    print("boto3 is required: pip install boto3", file=sys.stderr)
    raise SystemExit(2) from None


#: Service tables holding runtime-resource records. Mirrors
#: ``Deprovision.SERVICE_TABLE_NAMES`` in ``infra/constants/_deploy.py``; a table missing
#: here is simply not snapshotted, which is why the snapshot prints what it found.
SERVICE_TABLE_SHORT_NAMES = (
    "connectors",
    "pipelines",
    "nodes",
    "agents",
    "config",
    "entities",
    "assets",
    "search",
    "models",
    "models-runtime",
    "collections",
)

#: Reserved owner of deployment-wide runtime rows. Duplicated from
#: ``shared_utilities.reserved_tenants.PLATFORM_TENANT_ID`` on purpose — this script runs
#: with nothing but boto3 — and pinned equal to it by
#: ``backend/tests/deprovision/test_teardown_script_platform_rows.py``.
PLATFORM_TENANT_ID = "PLATFORM"

#: Model-serving resource types in deletion order. Mirrors the relative order of
#: ``DELETION_ORDER`` in ``shared_utilities.runtime_registry`` (pinned by the same test).
MODEL_SWEEP_ORDER = (
    "cloudwatch_alarm",
    "autoscaling_target",
    "sagemaker_endpoint",
    "sagemaker_endpoint_config",
    "sagemaker_model",
)

#: How long to wait for a SageMaker endpoint to disappear after DeleteEndpoint.
ENDPOINT_WAIT = {"Delay": 15, "MaxAttempts": 40}

#: The categories the verification counts to zero. Anything non-zero means the next
#: "from scratch" deploy is not from scratch, so a test run against it proves nothing.
VERIFY_CATEGORIES = (
    "cloudformation stacks",
    "lambda functions",
    "ssm parameters",
    "log groups",
    "iam roles",
    "sqs queues",
    "s3 buckets",
    "event buses",
    "cognito user pools",
    "dynamodb tables",
    # Added after a teardown that reported "empty" while these were still live. The
    # Rekognition collection is the one that matters most: AGENTS.md records that it is
    # billed per stored face vector, so it keeps costing money after the deployment is
    # gone. ECS task definitions are free but make "empty" untrue.
    "state machines",
    "rekognition collections",
    "ecr repositories",
    "ecs task definitions",
    # Model serving: an endpoint bills per instance-hour, so "empty" has to include it.
    "sagemaker endpoints",
    "sagemaker endpoint configs",
    "sagemaker models",
    "autoscaling targets",
    "model alarms",
    "registry platform model rows still live",
    # Added after a rebuild on EventsV2: the classic "event buses" count cannot see a
    # V2 bus, and pipeline schedule triggers live in Scheduler, which nothing counted.
    "eventsv2 buses",
    "scheduler schedules",
)


def log(message: str) -> None:
    print(message, flush=True)


def _is_not_found(exc: ClientError) -> bool:
    """Every "already gone" shape this script meets.

    SageMaker answers ``ValidationException: Could not find ...`` for a missing model,
    endpoint config or endpoint, and Application Auto Scaling answers
    ``ObjectNotFoundException`` for a missing target — neither is a NotFound code, and
    treating them as failures would report a clean teardown as a broken one.
    """
    error = exc.response.get("Error", {})
    code = error.get("Code", "")
    if code in (
        "ResourceNotFoundException",
        "ResourceNotFound",
        "NoSuchEntity",
        "NoSuchBucket",
        "404",
        "ObjectNotFoundException",
    ):
        return True
    message = str(error.get("Message", "")).lower()
    return code in ("ValidationException", "ValidationError") and (
        "could not find" in message or "no scalable target found" in message
    )


def _safe(action: Callable[[], Any], what: str, failures: list[str]) -> bool:
    """Run one deletion, recording rather than raising on failure.

    A sweep must keep going: one undeletable resource must not hide the other 300. Every
    failure is collected and reported at the end with its reason, because a silent
    failure here becomes a mysterious ``ResourceExistenceCheck`` on the next deploy.
    """
    try:
        action()
        return True
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if _is_not_found(exc):
            return False  # already gone: the desired state, not a failure
        failures.append(f"{what}: {code or exc}")
        return False
    except Exception as exc:  # noqa: BLE001 - a sweep reports, never aborts
        failures.append(f"{what}: {exc}")
        return False


# ---------------------------------------------------------------------------
# Snapshot (run BEFORE the destroy)
# ---------------------------------------------------------------------------


def snapshot_registry(
    session: Any, prefix: str, environment: str, out_path: str
) -> int:
    """Write every runtime-resource record to ``out_path``.

    Filters on ``resource_type`` being present rather than on the ``RESOURCE#`` sort-key
    prefix alone: the templates catalog uses ``RESOURCE#<id>#META`` for its own rows, and
    a prefix-only scan picked up 273 of them alongside 357 real resources.
    """
    ddb = session.client("dynamodb")
    from boto3.dynamodb.types import TypeDeserializer

    deserialize = TypeDeserializer().deserialize
    rows: list[dict[str, Any]] = []

    for short in SERVICE_TABLE_SHORT_NAMES:
        table = f"{prefix}-{environment}-{short}"
        try:
            pages = ddb.get_paginator("scan").paginate(TableName=table)
            for page in pages:
                for raw in page.get("Items", []):
                    item = {k: deserialize(v) for k, v in raw.items()}
                    if not str(item.get("SK", "")).startswith("RESOURCE#"):
                        continue
                    resource_type = str(item.get("resource_type") or "")
                    if not resource_type:
                        continue  # a catalog row, not a runtime resource
                    rows.append(
                        {
                            "table": table,
                            # Kept so PLATFORM (deployment-wide) rows can be told
                            # apart from tenant rows after the tables are gone.
                            "tenant_id": row_tenant_id(item),
                            "resource_type": resource_type,
                            "physical_id": str(item.get("physical_id") or ""),
                            "arn": str(item.get("arn") or ""),
                            "service": str(item.get("service") or ""),
                            "region": str(item.get("region") or ""),
                            "account_id": str(item.get("account_id") or ""),
                            "extra": item.get("extra") or {},
                        }
                    )
        except ClientError:
            continue  # table absent in this environment

    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(rows, handle, indent=2, default=str)

    by_type: dict[str, int] = {}
    for row in rows:
        by_type[row["resource_type"]] = by_type.get(row["resource_type"], 0) + 1
    log(f"Snapshotted {len(rows)} runtime resources to {out_path}")
    for resource_type, count in sorted(by_type.items()):
        log(f"   {resource_type:<26} {count}")
    if not rows:
        log("   NOTE: none found. Either already swept, or the tables are gone.")
    return len(rows)


# ---------------------------------------------------------------------------
# Registry row selection
# ---------------------------------------------------------------------------


def row_tenant_id(row: dict[str, Any]) -> str:
    """The owning tenant of a registry row: ``tenant_id``, else parsed from ``PK``."""
    tenant = str(row.get("tenant_id") or "")
    if tenant:
        return tenant
    pk = str(row.get("PK") or "")
    return pk.split("#", 1)[1].split("#", 1)[0] if pk.startswith("TENANT#") else ""


def select_platform_model_rows(registry: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The deployment-wide model rows to sweep, in deletion order.

    A row qualifies when its resource type is in :data:`MODEL_SWEEP_ORDER` and it is
    owned by ``PLATFORM`` (case-insensitive, like every reserved-id check). A snapshot
    taken before ``tenant_id`` was recorded has no owner on its rows; such a row still
    qualifies when it came from the ``models-runtime`` table, which holds only
    PLATFORM rows by design. A tenant-owned row never qualifies — the
    script's model sweep must not be able to reach a tenant's resources any more
    than tenant deprovision can reach the platform's.
    """
    rank = {resource_type: index for index, resource_type in enumerate(MODEL_SWEEP_ORDER)}
    selected = []
    for row in registry:
        if row.get("resource_type") not in rank:
            continue
        tenant = row_tenant_id(row).strip().upper()
        legacy_runtime_row = not tenant and str(row.get("table", "")).endswith("-models-runtime")
        if tenant == PLATFORM_TENANT_ID or legacy_runtime_row:
            selected.append(row)
    return sorted(selected, key=lambda row: rank[row["resource_type"]])


def _scaling_key(row: dict[str, Any]) -> dict[str, str]:
    extra = row.get("extra") or {}
    key = {
        "ServiceNamespace": extra.get("service_namespace") or "",
        "ResourceId": extra.get("resource_id") or "",
        "ScalableDimension": extra.get("scalable_dimension") or "",
    }
    missing = [name for name, value in key.items() if not value]
    if missing:
        raise ValueError(f"autoscaling_target {row.get('physical_id')!r} lacks {missing}")
    return key


def _delete_model_row(session: Any, row: dict[str, Any]) -> None:
    """Delete one model-serving resource. Raises ClientError/ValueError on failure."""
    resource_type = row["resource_type"]
    name = row["physical_id"]
    if resource_type == "cloudwatch_alarm":
        session.client("cloudwatch").delete_alarms(AlarmNames=[name])
    elif resource_type == "autoscaling_target":
        aas = session.client("application-autoscaling")
        key = _scaling_key(row)
        for page in aas.get_paginator("describe_scaling_policies").paginate(**key):
            for policy in page.get("ScalingPolicies", []):
                aas.delete_scaling_policy(PolicyName=policy["PolicyName"], **key)
        aas.deregister_scalable_target(**key)
    elif resource_type == "sagemaker_endpoint":
        sm = session.client("sagemaker")
        sm.delete_endpoint(EndpointName=name)
        # Billed per instance-hour until it is actually GONE, not merely Deleting.
        sm.get_waiter("endpoint_deleted").wait(EndpointName=name, WaiterConfig=ENDPOINT_WAIT)
    elif resource_type == "sagemaker_endpoint_config":
        session.client("sagemaker").delete_endpoint_config(EndpointConfigName=name)
    elif resource_type == "sagemaker_model":
        session.client("sagemaker").delete_model(ModelName=name)
    else:  # pragma: no cover - select_platform_model_rows filters to known types
        raise ValueError(f"not a model-serving type: {resource_type}")


def _model_row_exists(session: Any, row: dict[str, Any]) -> bool:
    """Read-only: is the resource a PLATFORM model row names still there?"""
    resource_type = row["resource_type"]
    name = row["physical_id"]
    try:
        if resource_type == "cloudwatch_alarm":
            resp = session.client("cloudwatch").describe_alarms(AlarmNames=[name])
            return bool(resp.get("MetricAlarms") or resp.get("CompositeAlarms"))
        if resource_type == "autoscaling_target":
            key = _scaling_key(row)
            resp = session.client("application-autoscaling").describe_scalable_targets(
                ServiceNamespace=key["ServiceNamespace"],
                ResourceIds=[key["ResourceId"]],
                ScalableDimension=key["ScalableDimension"],
            )
            return bool(resp.get("ScalableTargets"))
        sm = session.client("sagemaker")
        if resource_type == "sagemaker_endpoint":
            sm.describe_endpoint(EndpointName=name)
        elif resource_type == "sagemaker_endpoint_config":
            sm.describe_endpoint_config(EndpointConfigName=name)
        else:
            sm.describe_model(ModelName=name)
        return True
    except ClientError as exc:
        if _is_not_found(exc):
            return False
        raise


# ---------------------------------------------------------------------------
# Sweep (run AFTER the destroy)
# ---------------------------------------------------------------------------


def sweep_registry_models(
    session: Any, registry: list[dict[str, Any]], apply: bool, failures: list[str]
) -> int:
    """Delete the PLATFORM model-serving resources the registry names, in order.

    Runs before the IAM-role sweep: a SageMaker model names its execution role.
    """
    rows = select_platform_model_rows(registry)
    if not rows:
        return 0
    log(f"\nPLATFORM model resources from the registry ({len(rows)}):")
    done = 0
    for row in rows:
        what = f"{row['resource_type']} {row['physical_id']}"
        log(f"   {'DELETE' if apply else 'would delete'} {what}")
        if apply and _safe(lambda r=row: _delete_model_row(session, r), what, failures):
            done += 1
    return len(rows) if not apply else done


def sweep_registry_rules(
    session: Any, registry: list[dict[str, Any]], apply: bool, failures: list[str]
) -> int:
    """Delete EventBridge rules named by the registry, targets first, bus included."""
    events = session.client("events")
    rules = [r for r in registry if r["resource_type"] == "eventbridge_rule"]
    if not rules:
        return 0
    log(f"\nEventBridge rules from the registry ({len(rules)}):")
    done = 0
    for row in rules:
        name = row["physical_id"]
        bus = (row.get("extra") or {}).get("event_bus_name") or "default"
        log(f"   {'DELETE' if apply else 'would delete'} {name}  (bus: {bus})")
        if not apply:
            continue
        # Two different parameter names for one concept: the target APIs take `Rule`,
        # `delete_rule` takes `Name`. Sharing one kwargs dict between them fails
        # validation ("Unknown parameter Name, must be one of: Rule, ...").
        bus_kwargs = {} if bus == "default" else {"EventBusName": bus}
        target_kwargs = {"Rule": name, **bus_kwargs}
        # Targets first: DeleteRule refuses a rule that still has any.
        try:
            targets = events.list_targets_by_rule(**target_kwargs).get("Targets", [])
            if targets:
                events.remove_targets(
                    **target_kwargs, Ids=[t["Id"] for t in targets], Force=True
                )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code != "ResourceNotFoundException":
                failures.append(f"remove_targets {name}: {code}")
        # `name=name, kw=bus_kwargs` binds this iteration's values. `_safe` calls the
        # lambda immediately, so late binding happens to be harmless here — but a rule
        # deleted on the wrong bus reports success and leaves the rule firing, which is
        # not a failure mode worth leaving one refactor away.
        if _safe(
            lambda name=name, kw=bus_kwargs: events.delete_rule(
                Name=name, **kw, Force=True
            ),
            f"rule {name}",
            failures,
        ):
            done += 1
    return len(rules) if not apply else done


def sweep_lambdas(session: Any, token: str, apply: bool, failures: list[str]) -> int:
    client = session.client("lambda")
    names = [
        fn["FunctionName"]
        for page in client.get_paginator("list_functions").paginate()
        for fn in page["Functions"]
        if fn["FunctionName"].startswith(token)
    ]
    log(f"\nLambda functions matching {token}* ({len(names)}):")
    done = 0
    for name in names:
        log(f"   {'DELETE' if apply else 'would delete'} {name}")
        if apply and _safe(
            lambda n=name: client.delete_function(FunctionName=n),
            f"lambda {name}",
            failures,
        ):
            done += 1
    return len(names) if not apply else done


def sweep_queues(session: Any, token: str, apply: bool, failures: list[str]) -> int:
    client = session.client("sqs")
    urls: list[str] = []
    for page in client.get_paginator("list_queues").paginate(QueueNamePrefix=token):
        urls.extend(page.get("QueueUrls") or [])
    log(f"\nSQS queues matching {token}* ({len(urls)}):")
    done = 0
    for url in urls:
        log(f"   {'DELETE' if apply else 'would delete'} {url.rsplit('/', 1)[-1]}")
        if apply and _safe(
            lambda u=url: client.delete_queue(QueueUrl=u), f"queue {url}", failures
        ):
            done += 1
    return len(urls) if not apply else done


def api_access_log_group(prefix: str, environment: str) -> str:
    """The REST API access log group (``ApiGateway.access_log_group_name`` + ``-{env}``).

    The environment comes AFTER ``access-logs``, so neither ``{prefix}-{env}`` nor any
    other environment token occurs in the name.
    """
    return f"/aws/apigateway/{prefix}-access-logs-{environment}"


def log_group_belongs(name: str, prefix: str, environment: str) -> bool:
    """Whether a log group belongs to this environment — see lesson 1 in the module docstring.

    Three name forms: ``{prefix}-{env}`` anywhere in the path (most groups, including
    ``/aws/apigateway/{prefix}-{env}-...``); ``{prefix}_{env}_`` anywhere, because AgentCore
    runtime names cannot contain a hyphen and their log groups are
    ``/aws/bedrock-agentcore/runtimes/{prefix}_{env}_...``; and the REST API access log group.
    """
    return (
        f"{prefix}-{environment}" in name
        or f"{prefix}_{environment}_" in name
        or name == api_access_log_group(prefix, environment)
    )


def sweep_log_groups(
    session: Any,
    prefix: str,
    environment: str,
    apply: bool,
    failures: list[str],
    api_stage_live: bool = False,
) -> int:
    """Log groups that belong to the environment (``log_group_belongs``).

    While the API stage still exists, API Gateway re-creates its access log group on the
    next request, so that one group is left until the ApiStack is gone.
    """
    client = session.client("logs")
    access_logs = api_access_log_group(prefix, environment)
    names = [
        lg["logGroupName"]
        for page in client.get_paginator("describe_log_groups").paginate()
        for lg in page["logGroups"]
        if log_group_belongs(lg["logGroupName"], prefix, environment)
    ]
    if api_stage_live and access_logs in names:
        names.remove(access_logs)
        log(f"\nKeeping {access_logs}: the API stage still exists and would re-create it.")
    log(
        f"\nLog groups containing {prefix}-{environment} or {prefix}_{environment}_, "
        f"and {access_logs} ({len(names)}):"
    )
    for name in names[:10]:
        log(f"   {'DELETE' if apply else 'would delete'} {name}")
    if len(names) > 10:
        log(f"   ... and {len(names) - 10} more")
    done = 0
    for name in names:
        if apply and _safe(
            lambda n=name: client.delete_log_group(logGroupName=n),
            f"log group {name}",
            failures,
        ):
            done += 1
    return len(names) if not apply else done


def sweep_ssm(session: Any, path: str, apply: bool, failures: list[str]) -> int:
    client = session.client("ssm")
    names: list[str] = []
    try:
        pages = client.get_paginator("get_parameters_by_path").paginate(
            Path=path, Recursive=True, WithDecryption=False
        )
        for page in pages:
            names.extend(p["Name"] for p in page.get("Parameters", []))
    except ClientError as exc:
        failures.append(f"ssm list {path}: {exc}")
    log(f"\nSSM parameters under {path} ({len(names)}):")
    done = 0
    # delete_parameters takes at most 10 names per call.
    for start in range(0, len(names), 10):
        batch = names[start : start + 10]
        if not apply:
            continue
        if _safe(
            lambda b=batch: client.delete_parameters(Names=b),
            f"ssm batch {start}",
            failures,
        ):
            done += len(batch)
    if not apply:
        done = len(names)
    return done


def sweep_roles(session: Any, token: str, apply: bool, failures: list[str]) -> int:
    """IAM roles, after detaching managed policies and deleting inline ones.

    ``delete_role`` refuses a role that still carries either, and a role holding a
    CloudFormation-managed permissions boundary makes the boundary policy undeletable —
    which is how an unswept role blocks a whole teardown rather than merely leaking.
    """
    client = session.client("iam")
    names = [
        role["RoleName"]
        for page in client.get_paginator("list_roles").paginate()
        for role in page["Roles"]
        if role["RoleName"].startswith(token)
    ]
    log(f"\nIAM roles matching {token}* ({len(names)}):")
    done = 0
    for name in names:
        log(f"   {'DELETE' if apply else 'would delete'} {name}")
        if not apply:
            continue
        for policy in client.list_attached_role_policies(RoleName=name).get(
            "AttachedPolicies", []
        ):
            _safe(
                lambda n=name, a=policy["PolicyArn"]: client.detach_role_policy(
                    RoleName=n, PolicyArn=a
                ),
                f"detach {policy['PolicyName']} from {name}",
                failures,
            )
        for inline in client.list_role_policies(RoleName=name).get("PolicyNames", []):
            _safe(
                lambda n=name, p=inline: client.delete_role_policy(
                    RoleName=n, PolicyName=p
                ),
                f"inline {inline} on {name}",
                failures,
            )
        for profile in client.list_instance_profiles_for_role(RoleName=name).get(
            "InstanceProfiles", []
        ):
            _safe(
                lambda n=name, p=profile["InstanceProfileName"]: (
                    client.remove_role_from_instance_profile(
                        InstanceProfileName=p, RoleName=n
                    )
                ),
                f"instance profile {profile['InstanceProfileName']}",
                failures,
            )
        if _safe(
            lambda n=name: client.delete_role(RoleName=n), f"role {name}", failures
        ):
            done += 1
    return len(names) if not apply else done


def sweep_task_definitions(
    session: Any, token: str, apply: bool, failures: list[str]
) -> int:
    """Deregister ACTIVE ECS task definitions.

    Added because a real teardown left two behind (``*-audio_proxy:1``,
    ``*-stem_proxy:1``) that neither the sweep nor the verification looked for. They cost
    nothing, which is exactly why they go unnoticed — but "the environment is empty" has
    to mean it, or the next from-scratch test is measured against a dirty baseline.

    Deregistration is the only operation ECS offers; AWS reaps the definition later.
    """
    client = session.client("ecs")
    arns = [
        arn
        for page in client.get_paginator("list_task_definitions").paginate(
            status="ACTIVE"
        )
        for arn in page["taskDefinitionArns"]
        if token in arn
    ]
    log(f"\nECS task definitions matching {token} ({len(arns)}):")
    done = 0
    for arn in arns:
        log(f"   {'DEREGISTER' if apply else 'would deregister'} {arn.split('/')[-1]}")
        if apply and _safe(
            lambda a=arn: client.deregister_task_definition(taskDefinition=a),
            f"task definition {arn}",
            failures,
        ):
            done += 1
    return len(arns) if not apply else done


def sweep_state_machines(
    session: Any, token: str, apply: bool, failures: list[str]
) -> int:
    """Step Functions state machines, after stopping their running executions.

    ``delete_state_machine`` on a machine with a RUNNING execution only marks it
    ``DELETING``; it stays listed (and counted by ``--verify``) until the execution
    ends, which for a waiting pipeline run can be days. Found on a test deployment: a deleted
    pipeline's state machine with one execution parked on a task token.
    """
    client = session.client("stepfunctions")
    machines = [
        m
        for page in client.get_paginator("list_state_machines").paginate()
        for m in page["stateMachines"]
        if m["name"].startswith(token)
    ]
    log(f"\nState machines matching {token}* ({len(machines)}):")
    done = 0
    for machine in machines:
        arn = machine["stateMachineArn"]
        running = [
            e["executionArn"]
            for page in client.get_paginator("list_executions").paginate(
                stateMachineArn=arn, statusFilter="RUNNING"
            )
            for e in page["executions"]
        ]
        suffix = f" (stopping {len(running)} running execution(s))" if running else ""
        log(f"   {'DELETE' if apply else 'would delete'} {machine['name']}{suffix}")
        if not apply:
            continue
        for execution in running:
            _safe(
                lambda e=execution: client.stop_execution(
                    executionArn=e, error="Teardown", cause="teardown-sweep-orphans.py"
                ),
                f"stop execution {execution}",
                failures,
            )
        if _safe(
            lambda a=arn: client.delete_state_machine(stateMachineArn=a),
            f"state machine {machine['name']}",
            failures,
        ):
            done += 1
    return len(machines) if not apply else done


def sweep_schedules(session: Any, token: str, apply: bool, failures: list[str]) -> int:
    """EventBridge Scheduler schedules and the environment's schedule groups.

    Pipeline schedule triggers live in the ``{token}pipelines`` group; a schedule
    left behind keeps firing at a target that no longer exists. Groups named for the
    environment are deleted too (that deletes their schedules); schedules named for
    the environment in any other group are deleted one by one.
    """
    client = session.client("scheduler")
    groups = [
        g["Name"]
        for page in client.get_paginator("list_schedule_groups").paginate()
        for g in page["ScheduleGroups"]
        if g["Name"].startswith(token)
    ]
    loose = [
        (s["GroupName"], s["Name"])
        for page in client.get_paginator("list_schedules").paginate(NamePrefix=token)
        for s in page["Schedules"]
        if s["GroupName"] not in groups
    ]
    log(
        f"\nScheduler groups matching {token}* ({len(groups)}), other schedules ({len(loose)}):"
    )
    done = 0
    for group in groups:
        log(
            f"   {'DELETE' if apply else 'would delete'} group {group} (and its schedules)"
        )
        if apply and _safe(
            lambda g=group: client.delete_schedule_group(Name=g),
            f"group {group}",
            failures,
        ):
            done += 1
    for group, name in loose:
        log(f"   {'DELETE' if apply else 'would delete'} {group}/{name}")
        if apply and _safe(
            lambda g=group, n=name: client.delete_schedule(GroupName=g, Name=n),
            f"schedule {group}/{name}",
            failures,
        ):
            done += 1
    return len(groups) + len(loose) if not apply else done


def _v2_buses(client: Any, token: str) -> list[dict[str, Any]]:
    return [
        bus
        for page in client.get_paginator("list_event_buses").paginate(NamePrefix=token)
        for bus in page["EventBuses"]
    ]


def sweep_eventsv2(
    session: Any, token: str, data_plane_live: bool, apply: bool, failures: list[str]
) -> int:
    """EventsV2 subscribers and event sources on the environment's bus, then the bus.

    The provisioners create pipeline-trigger and connector-route subscribers at run
    time. Any left on the bus block ``DataPlaneStack`` from deleting it, the V2 twin
    of lesson 2 above. The bus itself is deleted only once ``DataPlaneStack`` is
    gone, so this never races CloudFormation for a resource it still owns.
    """
    try:
        client = session.client("eventbridgev2")
    except UnknownServiceError:
        failures.append("eventsv2: this boto3 has no eventbridgev2 client; upgrade it")
        return 0
    buses = _v2_buses(client, token)
    log(f"\nEventsV2 buses matching {token}* ({len(buses)}):")
    count = done = 0
    for bus in buses:
        arn = bus["EventBusArn"]
        subscribers = [
            s["SubscriberArn"]
            for page in client.get_paginator("list_subscribers").paginate(
                EventBusArn=arn
            )
            for s in page["Subscribers"]
        ]
        sources = [
            s["EventSourceArn"]
            for page in client.get_paginator("list_event_sources").paginate(
                EventBusArn=arn
            )
            for s in page["EventSources"]
        ]
        delete_bus = not data_plane_live
        log(
            f"   {bus['Name']}: {len(subscribers)} subscriber(s), {len(sources)} event "
            f"source(s); bus {'deleted after' if delete_bus else 'kept (DataPlaneStack live)'}"
        )
        count += len(subscribers) + len(sources) + int(delete_bus)
        if not apply:
            continue
        for sub in subscribers:
            log(f"   DELETE subscriber {sub.rsplit('/', 2)[-2]}")
            if _safe(
                lambda a=sub: client.delete_subscriber(SubscriberArn=a),
                f"subscriber {sub}",
                failures,
            ):
                done += 1
        for src in sources:
            log(f"   DELETE event source {src.rsplit('/', 2)[-2]}")
            if _safe(
                lambda a=src: client.delete_event_source(EventSourceArn=a),
                f"event source {src}",
                failures,
            ):
                done += 1
        if delete_bus and _safe(
            lambda a=arn: client.delete_event_bus(EventBusArn=a),
            f"V2 bus {bus['Name']}",
            failures,
        ):
            done += 1
    return count if not apply else done


def _stack_live(session: Any, name: str) -> bool:
    try:
        stacks = session.client("cloudformation").describe_stacks(StackName=name)[
            "Stacks"
        ]
    except ClientError:
        return False  # "does not exist"
    return any(s["StackStatus"] != "DELETE_COMPLETE" for s in stacks)


def sweep_buckets(session: Any, token: str, apply: bool, failures: list[str]) -> int:
    """Buckets, emptied first — including every version and delete marker.

    The logs bucket has versioning on, so ``delete_bucket`` fails until the versions are
    gone. Deleting only current objects is the mistake that leaves it undeletable.
    """
    client = session.client("s3")
    names = [
        b["Name"]
        for b in client.list_buckets()["Buckets"]
        if b["Name"].startswith(token)
    ]
    log(f"\nS3 buckets matching {token}* ({len(names)}):")
    done = 0
    for name in names:
        log(f"   {'EMPTY + DELETE' if apply else 'would empty + delete'} {name}")
        if not apply:
            continue
        emptied = True
        for paginator, key in (
            ("list_object_versions", "Versions"),
            ("list_object_versions", "DeleteMarkers"),
            ("list_objects_v2", "Contents"),
        ):
            try:
                for page in client.get_paginator(paginator).paginate(Bucket=name):
                    batch = [
                        {
                            "Key": o["Key"],
                            **(
                                {"VersionId": o["VersionId"]}
                                if "VersionId" in o
                                else {}
                            ),
                        }
                        for o in page.get(key, [])
                    ]
                    for start in range(0, len(batch), 1000):
                        client.delete_objects(
                            Bucket=name, Delete={"Objects": batch[start : start + 1000]}
                        )
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code not in ("NoSuchBucket", "NoSuchKey"):
                    failures.append(f"empty {name} ({key}): {code}")
                    emptied = False
        if emptied and _safe(
            lambda n=name: client.delete_bucket(Bucket=n), f"bucket {name}", failures
        ):
            done += 1
    return len(names) if not apply else done


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def verify(
    session: Any,
    token: str,
    ssm_path: str,
    registry: list[dict[str, Any]] | None = None,
    *,
    prefix: str,
    environment: str,
) -> dict[str, int]:
    """Count what still carries the environment's name, across every category in VERIFY_CATEGORIES.

    With a registry snapshot, also counts the PLATFORM model rows whose resource is
    still live — the check that a model resource named by the registry, rather than
    merely matching the name glob, really went.
    """
    counts: dict[str, int] = {}

    cfn = session.client("cloudformation")
    counts["cloudformation stacks"] = sum(
        1
        for page in cfn.get_paginator("list_stacks").paginate()
        for st in page["StackSummaries"]
        if st["StackName"].startswith(token) and st["StackStatus"] != "DELETE_COMPLETE"
    )

    lam = session.client("lambda")
    counts["lambda functions"] = sum(
        1
        for page in lam.get_paginator("list_functions").paginate()
        for fn in page["Functions"]
        if fn["FunctionName"].startswith(token)
    )

    ssm = session.client("ssm")
    total = 0
    try:
        for page in ssm.get_paginator("get_parameters_by_path").paginate(
            Path=ssm_path, Recursive=True
        ):
            total += len(page.get("Parameters", []))
    except ClientError:
        pass
    counts["ssm parameters"] = total

    logs = session.client("logs")
    counts["log groups"] = sum(
        1
        for page in logs.get_paginator("describe_log_groups").paginate()
        for lg in page["logGroups"]
        if log_group_belongs(lg["logGroupName"], prefix, environment)
    )

    iam = session.client("iam")
    counts["iam roles"] = sum(
        1
        for page in iam.get_paginator("list_roles").paginate()
        for role in page["Roles"]
        if role["RoleName"].startswith(token)
    )

    sqs = session.client("sqs")
    queues = 0
    for page in sqs.get_paginator("list_queues").paginate(QueueNamePrefix=token):
        queues += len(page.get("QueueUrls") or [])
    counts["sqs queues"] = queues

    s3 = session.client("s3")
    counts["s3 buckets"] = sum(
        1 for b in s3.list_buckets()["Buckets"] if b["Name"].startswith(token)
    )

    events = session.client("events")
    counts["event buses"] = sum(
        1
        for bus in events.list_event_buses().get("EventBuses", [])
        if bus["Name"].startswith(token)
    )

    cognito = session.client("cognito-idp")
    counts["cognito user pools"] = sum(
        1
        for pool in cognito.list_user_pools(MaxResults=60).get("UserPools", [])
        if token in pool["Name"]
    )

    ddb = session.client("dynamodb")
    counts["dynamodb tables"] = sum(
        1
        for page in ddb.get_paginator("list_tables").paginate()
        for name in page["TableNames"]
        if name.startswith(token)
    )

    sfn = session.client("stepfunctions")
    counts["state machines"] = sum(
        1
        for page in sfn.get_paginator("list_state_machines").paginate()
        for machine in page["stateMachines"]
        if machine["name"].startswith(token)
    )

    # A face collection outlives its stack and is billed per stored vector.
    try:
        rekognition = session.client("rekognition")
        counts["rekognition collections"] = sum(
            1
            for page in rekognition.get_paginator("list_collections").paginate()
            for collection in page.get("CollectionIds", [])
            if token.rstrip("-").replace("-", "") in collection.replace("-", "")
            or token in collection
        )
    except ClientError:
        counts["rekognition collections"] = 0

    try:
        ecr = session.client("ecr")
        counts["ecr repositories"] = sum(
            1
            for page in ecr.get_paginator("describe_repositories").paginate()
            for repo in page["repositories"]
            if token in repo["repositoryName"]
            or token.replace("-", "_") in repo["repositoryName"]
        )
    except ClientError:
        counts["ecr repositories"] = 0

    ecs = session.client("ecs")
    counts["ecs task definitions"] = sum(
        1
        for page in ecs.get_paginator("list_task_definitions").paginate(status="ACTIVE")
        for arn in page["taskDefinitionArns"]
        if token in arn
    )

    sm = session.client("sagemaker")
    for category, paginator, key, field in (
        ("sagemaker endpoints", "list_endpoints", "Endpoints", "EndpointName"),
        (
            "sagemaker endpoint configs",
            "list_endpoint_configs",
            "EndpointConfigs",
            "EndpointConfigName",
        ),
        ("sagemaker models", "list_models", "Models", "ModelName"),
    ):
        try:
            counts[category] = sum(
                1
                for page in sm.get_paginator(paginator).paginate(NameContains=token)
                for entry in page.get(key, [])
                if entry[field].startswith(token)
            )
        except ClientError:
            counts[category] = 0

    try:
        aas = session.client("application-autoscaling")
        counts["autoscaling targets"] = sum(
            1
            for page in aas.get_paginator("describe_scalable_targets").paginate(
                ServiceNamespace="sagemaker"
            )
            for target in page.get("ScalableTargets", [])
            if f"endpoint/{token}" in target["ResourceId"]
        )
    except ClientError:
        counts["autoscaling targets"] = 0

    cloudwatch = session.client("cloudwatch")
    counts["model alarms"] = sum(
        len(page.get("MetricAlarms", [])) + len(page.get("CompositeAlarms", []))
        for page in cloudwatch.get_paginator("describe_alarms").paginate(
            AlarmNamePrefix=f"{token}model-"
        )
    )

    live = 0
    for row in select_platform_model_rows(registry or []):
        try:
            live += 1 if _model_row_exists(session, row) else 0
        except (ClientError, ValueError):
            live += 1  # cannot prove it is gone, so it does not count as gone
    counts["registry platform model rows still live"] = live

    # The classic count above cannot see an EventsV2 bus, which is what the platform
    # now runs on; nor do runtime subscribers show up anywhere else.
    try:
        v2 = session.client("eventbridgev2")
        counts["eventsv2 buses"] = len(_v2_buses(v2, token))
    except (ClientError, UnknownServiceError):
        counts["eventsv2 buses"] = 0  # Region or SDK without EventsV2

    scheduler = session.client("scheduler")
    # Schedules and schedule groups: an empty group named for the environment is left
    # over just the same.
    counts["scheduler schedules"] = sum(
        1
        for page in scheduler.get_paginator("list_schedules").paginate()
        for s in page["Schedules"]
        if s["Name"].startswith(token) or s["GroupName"].startswith(token)
    ) + sum(
        1
        for page in scheduler.get_paginator("list_schedule_groups").paginate()
        for g in page["ScheduleGroups"]
        if g["Name"].startswith(token)
    )

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sweep post-destroy orphans and verify the environment is empty.",
    )
    parser.add_argument(
        "--profile",
        required=True,
        help="AWS profile. REQUIRED — never defaulted, so a sweep cannot hit another account.",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    parser.add_argument(
        "--prefix", default="ml2", help="Resource prefix (default: ml2)"
    )
    parser.add_argument(
        "--environment", default="dev", help="Environment (default: dev)"
    )
    parser.add_argument(
        "--registry",
        help=(
            "Registry snapshot JSON: the EventBridge-rule fallback and the PLATFORM "
            "model-resource sweep (and, with --verify, the live-row check)."
        ),
    )
    parser.add_argument(
        "--snapshot-registry",
        metavar="PATH",
        help="Snapshot the runtime registry and exit. Run BEFORE the destroy.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Only count the categories, change nothing.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete. Without it this is a dry run.",
    )
    args = parser.parse_args()

    token = f"{args.prefix}-{args.environment}-"
    ssm_path = f"/{args.prefix}/{args.environment}"
    session = boto3.Session(profile_name=args.profile, region_name=args.region)

    identity = session.client("sts").get_caller_identity()
    log(f"Account {identity['Account']}  region {args.region}  profile {args.profile}")
    log(
        f"Matching: {token}*   SSM: {ssm_path}   log groups: *{args.prefix}-{args.environment}*, "
        f"*{args.prefix}_{args.environment}_*, {api_access_log_group(args.prefix, args.environment)}"
    )

    if args.snapshot_registry:
        snapshot_registry(
            session, args.prefix, args.environment, args.snapshot_registry
        )
        return 0

    if args.verify:
        verify_registry: list[dict[str, Any]] = []
        if args.registry:
            with open(args.registry, encoding="utf-8") as handle:
                verify_registry = json.load(handle)
        counts = verify(
            session,
            token,
            ssm_path,
            verify_registry,
            prefix=args.prefix,
            environment=args.environment,
        )
        log("")
        worst = 0
        for category in VERIFY_CATEGORIES:
            count = counts.get(category, 0)
            worst = max(worst, count)
            log(f"   {category:<24} {count:>6}  {'ok' if count == 0 else 'NOT EMPTY'}")
        log("")
        if worst == 0:
            log("Empty. A deploy from here is genuinely from scratch.")
            return 0
        log("NOT empty — a 'from scratch' deploy from here would not be one.")
        return 1

    if not args.apply:
        log("\n*** DRY RUN — nothing will be deleted. Re-run with --apply. ***")

    registry: list[dict[str, Any]] = []
    if args.registry:
        with open(args.registry, encoding="utf-8") as handle:
            registry = json.load(handle)
        log(f"\nRegistry snapshot: {len(registry)} runtime resources")
    else:
        log("\nNo --registry given: the EventBridge-rule fallback is SKIPPED.")
        log("A rule left on a custom bus blocks that bus from being deleted.")
        log("The PLATFORM model-resource sweep is SKIPPED too — endpoints bill per hour.")

    failures: list[str] = []
    swept = {
        "eventbridge rules": sweep_registry_rules(session, registry, args.apply, failures),
        # Before the role sweep: a SageMaker model names its execution role.
        "platform model resources": sweep_registry_models(session, registry, args.apply, failures),
        "lambda functions": sweep_lambdas(session, token, args.apply, failures),
        "sqs queues": sweep_queues(session, token, args.apply, failures),
        # Log groups match on the BARE `<prefix>-dev` (the environment appears mid-path, as
        # in `/aws/apigateway/<prefix>-dev-...`), on `ml2_dev_` (AgentCore) and on the API
        # access log group, which waits for the ApiStack to be gone. See lesson 1.
        "log groups": sweep_log_groups(
            session,
            args.prefix,
            args.environment,
            args.apply,
            failures,
            api_stage_live=_stack_live(session, f"{token}ApiStack"),
        ),
        "ssm parameters": sweep_ssm(session, ssm_path, args.apply, failures),
        "iam roles": sweep_roles(session, token, args.apply, failures),
        "ecs task definitions": sweep_task_definitions(
            session, token, args.apply, failures
        ),
        "state machines": sweep_state_machines(session, token, args.apply, failures),
        "scheduler schedules": sweep_schedules(session, token, args.apply, failures),
        "eventsv2 resources": sweep_eventsv2(
            session,
            token,
            _stack_live(session, f"{token}DataPlaneStack"),
            args.apply,
            failures,
        ),
        "s3 buckets": sweep_buckets(session, token, args.apply, failures),
    }

    label = "would delete" if not args.apply else "deleted"
    log(f"\n--- summary ({label}) ---")
    for category, count in swept.items():
        log(f"   {category:<22} {count}")
    if failures:
        log(f"\n{len(failures)} failure(s) — each one can block the next deploy:")
        for failure in failures:
            log(f"   {failure}")
        return 1
    if args.apply:
        log("\nNow confirm with: --verify")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
