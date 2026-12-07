"""Scale-to-zero for an async endpoint, reproduced at runtime from ``SageMakerModel``.

The former CDK construct ``SageMakerModel`` (since deleted) defined, per async endpoint:

* a scalable target, min 0 / ``max_capacity``;
* ``BacklogPerInstance`` — target tracking on ``ApproximateBacklogSizePerInstance``
  (Average), target 5.0, scale-in cooldown 5 min, scale-out cooldown 1 min;
* ``WakeFromZero`` — a step policy (``ChangeInCapacity``, cooldown 5 min, +1 at or above
  the threshold) driven by an alarm on ``HasBacklogWithoutCapacity`` (Average, 1 min,
  ``>= 1``, one period). Target tracking cannot do 0 → 1: with no instance the
  per-instance metric has no value;
* the optional idle drain — a step policy (``ExactCapacity`` 0, cooldown 1 min) driven by
  an alarm on ``ApproximateBacklogSize`` (Maximum, 1 min, ``< 0.5`` for
  ``scale_in_idle_minutes`` of ``scale_in_idle_minutes`` periods, missing data not
  breaching).

The builders here return the exact request dicts (deterministic, so they live in the
plan); the executors call Application Auto Scaling and CloudWatch. Every function is
idempotent: ``Put*``/``Register*`` are upserts, and every delete treats not-found as done.
Registration of the target and the alarms is the driver's job, before these calls.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .clients import SageMakerClients, is_not_found
from .names import SCALABLE_DIMENSION, SERVICE_NAMESPACE, DeploymentNames

__all__ = [
    "BACKLOG_TARGET_VALUE",
    "alarm_requests",
    "alarms_present",
    "delete_alarms",
    "delete_policies",
    "deregister_target",
    "policies_present",
    "policy_arns",
    "policy_requests",
    "put_alarm",
    "put_policy",
    "register_target",
    "target_exists",
    "target_key",
    "target_request",
]

BACKLOG_TARGET_VALUE = 5.0
_NAMESPACE = "AWS/SageMaker"


def target_key(names: DeploymentNames) -> dict[str, str]:
    return {
        "ServiceNamespace": SERVICE_NAMESPACE,
        "ResourceId": names.resource_id,
        "ScalableDimension": SCALABLE_DIMENSION,
    }


def _dimensions(names: DeploymentNames) -> list[dict[str, str]]:
    return [{"Name": "EndpointName", "Value": names.endpoint}]


# ---------------------------------------------------------------------------
# Request builders (pure)
# ---------------------------------------------------------------------------


def target_request(
    names: DeploymentNames, *, max_capacity: int, tags: dict[str, str]
) -> dict[str, Any]:
    return {**target_key(names), "MinCapacity": 0, "MaxCapacity": max_capacity, "Tags": dict(tags)}


def policy_requests(names: DeploymentNames) -> list[dict[str, Any]]:
    key = target_key(names)
    return [
        {
            **key,
            "PolicyName": names.backlog_policy,
            "PolicyType": "TargetTrackingScaling",
            "TargetTrackingScalingPolicyConfiguration": {
                "TargetValue": BACKLOG_TARGET_VALUE,
                "CustomizedMetricSpecification": {
                    "MetricName": "ApproximateBacklogSizePerInstance",
                    "Namespace": _NAMESPACE,
                    "Dimensions": _dimensions(names),
                    "Statistic": "Average",
                },
                "ScaleInCooldown": 300,
                "ScaleOutCooldown": 60,
            },
        },
        {
            **key,
            "PolicyName": names.wake_policy,
            "PolicyType": "StepScaling",
            "StepScalingPolicyConfiguration": {
                "AdjustmentType": "ChangeInCapacity",
                "Cooldown": 300,
                "MetricAggregationType": "Average",
                # At or above the alarm threshold (1): +1 instance.
                "StepAdjustments": [{"MetricIntervalLowerBound": 0.0, "ScalingAdjustment": 1}],
            },
        },
        {
            **key,
            "PolicyName": names.idle_policy,
            "PolicyType": "StepScaling",
            "StepScalingPolicyConfiguration": {
                "AdjustmentType": "ExactCapacity",
                "Cooldown": 60,
                "StepAdjustments": [{"MetricIntervalUpperBound": 0.0, "ScalingAdjustment": 0}],
            },
        },
    ]


def alarm_requests(
    names: DeploymentNames, *, idle_minutes: int, tags: list[dict[str, str]]
) -> list[tuple[dict[str, Any], str]]:
    """``(PutMetricAlarm request without AlarmActions, policy name to act on)``.

    The action is the policy ARN, which Application Auto Scaling returns only at
    ``PutScalingPolicy`` time (it contains a UUID), so the driver resolves it then.
    """
    wake = {
        "AlarmName": names.wake_alarm,
        "AlarmDescription": f"{names.endpoint}: queued work and no instance; wake from zero",
        "ActionsEnabled": True,
        "Namespace": _NAMESPACE,
        "MetricName": "HasBacklogWithoutCapacity",
        "Dimensions": _dimensions(names),
        "Statistic": "Average",
        "Period": 60,
        "EvaluationPeriods": 1,
        "Threshold": 1.0,
        "ComparisonOperator": "GreaterThanOrEqualToThreshold",
        "Tags": [dict(t) for t in tags],
    }
    idle = {
        "AlarmName": names.idle_alarm,
        "AlarmDescription": (
            f"{names.endpoint}: no queued or running requests for {idle_minutes} minutes; "
            "drain to zero instances"
        ),
        "ActionsEnabled": True,
        "Namespace": _NAMESPACE,
        "MetricName": "ApproximateBacklogSize",
        "Dimensions": _dimensions(names),
        "Statistic": "Maximum",
        "Period": 60,
        "EvaluationPeriods": idle_minutes,
        "DatapointsToAlarm": idle_minutes,
        "Threshold": 0.5,
        "ComparisonOperator": "LessThanThreshold",
        "TreatMissingData": "notBreaching",
        "Tags": [dict(t) for t in tags],
    }
    return [(wake, names.wake_policy), (idle, names.idle_policy)]


# ---------------------------------------------------------------------------
# Executors
# ---------------------------------------------------------------------------


def differs(desired: Any, actual: Any) -> bool:
    """True when ``actual`` lacks or contradicts anything ``desired`` sets.

    Describe calls echo the request with extra read-only fields and floats for ints, so
    only keys the request sets are compared, numbers by value.
    """
    if isinstance(desired, dict):
        return not isinstance(actual, dict) or any(
            differs(v, actual.get(k)) for k, v in desired.items()
        )
    if isinstance(desired, list):
        return (
            not isinstance(actual, list)
            or len(desired) != len(actual)
            or any(differs(d, a) for d, a in zip(desired, actual, strict=True))
        )
    if isinstance(desired, (int, float)) and not isinstance(desired, bool):
        return not isinstance(actual, (int, float)) or float(desired) != float(actual)
    return desired != actual


def target_drift(
    clients: SageMakerClients, names: DeploymentNames, request: dict[str, Any]
) -> bool:
    key = target_key(names)
    resp = clients.autoscaling.describe_scalable_targets(
        ServiceNamespace=key["ServiceNamespace"],
        ResourceIds=[key["ResourceId"]],
        ScalableDimension=key["ScalableDimension"],
    )
    current = (resp.get("ScalableTargets") or [{}])[0]
    wanted = {k: request[k] for k in ("MinCapacity", "MaxCapacity") if k in request}
    return differs(wanted, current)


def drifted_policies(
    clients: SageMakerClients, names: DeploymentNames, requests: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The policy requests that are absent or whose configuration differs."""
    current = {p["PolicyName"]: p for p in _policies(clients, names)}
    out = []
    for request in requests:
        have = current.get(request["PolicyName"])
        config = {
            k: v
            for k, v in request.items()
            if k.endswith("PolicyConfiguration") or k == "PolicyType"
        }
        if have is None or differs(config, have):
            out.append(request)
    return out


def alarm_drift(clients: SageMakerClients, request: dict[str, Any], policy_arn: str) -> bool:
    resp = clients.cloudwatch.describe_alarms(AlarmNames=[request["AlarmName"]])
    current = (resp.get("MetricAlarms") or [{}])[0]
    wanted = {k: v for k, v in request.items() if k != "Tags"}
    return differs({**wanted, "AlarmActions": [policy_arn]}, current)


def target_exists(clients: SageMakerClients, names: DeploymentNames) -> bool:
    key = target_key(names)
    resp = clients.autoscaling.describe_scalable_targets(
        ServiceNamespace=key["ServiceNamespace"],
        ResourceIds=[key["ResourceId"]],
        ScalableDimension=key["ScalableDimension"],
    )
    return bool(resp.get("ScalableTargets"))


def register_target(clients: SageMakerClients, request: dict[str, Any]) -> None:
    clients.autoscaling.register_scalable_target(**request)


def _policies(clients: SageMakerClients, names: DeploymentNames) -> list[dict[str, Any]]:
    key = target_key(names)
    out: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        kwargs: dict[str, Any] = {
            "ServiceNamespace": key["ServiceNamespace"],
            "ResourceId": key["ResourceId"],
            "ScalableDimension": key["ScalableDimension"],
        }
        if token:
            kwargs["NextToken"] = token
        resp = clients.autoscaling.describe_scaling_policies(**kwargs)
        out += resp.get("ScalingPolicies", [])
        token = resp.get("NextToken")
        if not token:
            return out


def policies_present(clients: SageMakerClients, names: DeploymentNames) -> set[str]:
    return {p["PolicyName"] for p in _policies(clients, names)}


def policy_arns(clients: SageMakerClients, names: DeploymentNames) -> dict[str, str]:
    return {p["PolicyName"]: p["PolicyARN"] for p in _policies(clients, names)}


def put_policy(clients: SageMakerClients, request: dict[str, Any]) -> str:
    return str(clients.autoscaling.put_scaling_policy(**request).get("PolicyARN", ""))


def delete_policies(clients: SageMakerClients, names: DeploymentNames) -> None:
    """Delete every policy on the target (ours and any a previous version left)."""
    key = target_key(names)
    try:
        policies = _policies(clients, names)
    except Exception as exc:
        if is_not_found(exc):
            return
        raise
    for policy in policies:
        try:
            clients.autoscaling.delete_scaling_policy(PolicyName=policy["PolicyName"], **key)
        except Exception as exc:
            if not is_not_found(exc):
                raise


def deregister_target(clients: SageMakerClients, names: DeploymentNames) -> None:
    """Delete the policies first (a target-tracking policy owns alarms), then the target."""
    delete_policies(clients, names)
    try:
        clients.autoscaling.deregister_scalable_target(**target_key(names))
    except Exception as exc:
        if not is_not_found(exc):
            raise


def alarms_present(clients: SageMakerClients, alarm_names: Iterable[str]) -> set[str]:
    wanted = list(alarm_names)
    if not wanted:
        return set()
    resp = clients.cloudwatch.describe_alarms(AlarmNames=wanted)
    return {a["AlarmName"] for a in resp.get("MetricAlarms", [])}


def put_alarm(clients: SageMakerClients, request: dict[str, Any], policy_arn: str) -> None:
    clients.cloudwatch.put_metric_alarm(**request, AlarmActions=[policy_arn])


def delete_alarms(clients: SageMakerClients, alarm_names: Iterable[str]) -> None:
    names = list(alarm_names)
    if names:
        # DeleteAlarms is silent about alarms that do not exist.
        clients.cloudwatch.delete_alarms(AlarmNames=names)
