"""A fake SageMaker cloud for the ``sagemaker-async`` driver (conformance harness and unit tests).

Why a thin fake rather than moto for the conformance harness:

* the suite needs a fresh, isolated cloud per crash point (dozens per check) inside one
  process that ALSO runs a moto DynamoDB table (``table_support.runtime_table``); moto's
  backends are process-global per account and region;
* moto creates endpoints straight to ``InService`` and has no ``Failed`` /
  ``UpdateRollbackFailed`` transitions, no rollback of an ``UpdateEndpoint``, no refusal of
  an instance-type update while the variant is a scalable target, and its
  ``InvokeEndpointAsync`` returns static, random-bucket locations;
* the suite injects a crash before the n-th mutation, capacity / delete failures and a
  lost invocation answer.

So the clients here are hand-written fakes, but every call's parameters are validated
against the real botocore service model (``botocore.validate.validate_parameters``), and
errors are real :class:`~botocore.exceptions.ClientError` instances in the shapes AWS
returns (SageMaker's ``ValidationException`` "Could not find …", Application Auto
Scaling's ``ObjectNotFoundException``, S3's 404). ``test_sagemaker_async_moto.py`` runs the
same driver against moto for the control-plane calls moto does implement.

Like :class:`~tests.models.runtime.fake_local_driver.FakeCloud`, the fake enforces
registry-before-create: a create without its registry row raises
:class:`RegistryBeforeCreateViolation` unless ``enforce_registration`` is off.
"""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import botocore.session
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.validate import validate_parameters

from models.runtime.drivers.base import DeploymentRecord, RegistryRow
from models.runtime.drivers.sagemaker_async.clients import SageMakerClients

from .driver_sdk.fake_cloud import (  # noqa: F401 - SimulatedCrash is re-exported
    FakeCloudBase,
    RegistryBeforeCreateViolation,
    SimulatedCrash,
)

__all__ = ["SageMakerFakeCloud", "SimulatedCrash"]

_SESSION = botocore.session.get_session()
_MODELS: dict[str, Any] = {}


def _validate(service: str, method: str, params: dict[str, Any]) -> None:
    model = _MODELS.get(service)
    if model is None:
        model = _MODELS[service] = _SESSION.get_service_model(service)
    operation = "".join(part.capitalize() for part in method.split("_"))
    validate_parameters(params, model.operation_model(operation).input_shape)


def _error(code: str, message: str, status: int = 400, operation: str = "Op") -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation,
    )


def _not_found_sm(kind: str, arn: str) -> ClientError:
    return _error("ValidationException", f'Could not find {kind} "{arn}".')


@dataclass(kw_only=True)
class SageMakerFakeCloud(FakeCloudBase):
    account: str = "123456789012"
    region: str = "eu-west-1"
    models: dict[str, dict[str, Any]] = field(default_factory=dict)
    configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    endpoints: dict[str, dict[str, Any]] = field(default_factory=dict)
    tags: dict[str, dict[str, str]] = field(default_factory=dict)
    targets: dict[str, dict[str, Any]] = field(default_factory=dict)
    policies: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    alarms: dict[str, dict[str, Any]] = field(default_factory=dict)
    objects: dict[tuple[str, str], bytes] = field(default_factory=dict)
    #: every register_platform kwargs, in order (to assert service/region/extra)
    registry_calls: list[dict[str, Any]] = field(default_factory=list)
    #: every client call ``(service, method)``, mutating or not
    api_calls: list[tuple[str, str]] = field(default_factory=list)
    stopped: set[str] = field(default_factory=set)
    # -- behaviour knobs -------------------------------------------------------------
    #: describes a new endpoint stays ``Creating`` before ``InService``
    endpoint_ready_after_describes: int = 0
    #: describes a deleted endpoint stays ``Deleting`` before it is gone
    delete_lingers_describes: int = 0
    #: describes an endpoint stays ``Updating`` (a scale-in, say) after the next delete is
    #: rejected as in progress
    busy_for_describes: int = 0
    #: ``apply`` | ``rollback`` | ``pending`` | ``rollback_failed``
    update_mode: str = "apply"
    #: ``succeed`` | ``fail`` | ``queue``
    invocation_mode: str = "succeed"
    lose_next_answer: bool = False
    invoke_error: ClientError | None = None
    #: Like the worker's tag-conditioned IAM: deleting a resource that does not exist
    #: has no tags to match, so AWS answers AccessDenied instead of "not found".
    deny_absent_deletes: bool = False
    #: The next CreateEndpointConfig fails client-side, after CreateModel succeeded
    #: (an earlier live failure: an SDK that did not know a ProductionVariant field).
    fail_next_endpoint_config: bool = False
    quota_usage: float = 0.0
    #: ``ApproximateBacklogSize`` of every endpoint (``None``: no datapoint) and whether it errors.
    async_backlog: float | None = None
    backlog_unreadable: bool = False
    #: endpoint-usage quota limits per instance type, over ``endpoint_quota``
    #: ``CreationTime`` a new endpoint reports (``None``: the field is absent)
    endpoint_creation_time: datetime | None = None
    #: endpoint name -> log streams of ``/aws/sagemaker/Endpoints/<name>`` (absent: no log group)
    endpoint_log_streams: dict[str, list[str]] = field(default_factory=dict)
    #: the next ``describe_log_streams`` fails with this error
    logs_error: ClientError | None = None
    quota_by_type: dict[str, int] = field(default_factory=dict)
    quota_has_usage_metric: bool = True
    quota_unreadable: bool = False
    prices: dict[tuple[str, str], float] = field(default_factory=dict)

    # -- bookkeeping ---------------------------------------------------------------

    def target_name(self, resource_id: str) -> str:
        """The registered physical id of a scalable target, else its resource id."""
        for row in self.registry.values():
            if (
                row.resource_type == "autoscaling_target"
                and row.extra.get("resource_id") == resource_id
            ):
                return row.physical_id
        return resource_id

    def resource_names(self) -> set[str]:
        return (
            set(self.models)
            | set(self.configs)
            | set(self.endpoints)
            | set(self.alarms)
            | {self.target_name(rid) for rid in self.targets}
        )

    def arn(self, kind: str, name: str) -> str:
        if kind == "alarm":
            return f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:{name}"
        return f"arn:aws:sagemaker:{self.region}:{self.account}:{kind}/{name.lower()}"

    # -- clients -------------------------------------------------------------------

    def clients(self) -> SageMakerClients:
        return SageMakerClients(
            self.region,
            overrides={
                "sagemaker": _SageMaker(self),
                "runtime": _Runtime(self),
                "autoscaling": _AutoScaling(self),
                "cloudwatch": _CloudWatch(self),
                "s3": _S3(self),
                "logs": _Logs(self),
                "service_quotas": _ServiceQuotas(self),
                "pricing": _Pricing(self),
            },
        )

    @property
    def resource_registry(self) -> _Registry:
        return _Registry(self)

    @property
    def routing(self) -> _Routing:
        return _Routing(self)


class _Client:
    service = ""

    def __init__(self, cloud: SageMakerFakeCloud) -> None:
        self.cloud = cloud

    def _call(self, method: str, params: dict[str, Any]) -> None:
        self.cloud.api_calls.append((self.service, method))
        _validate(self.service, method, params)

    def _create_guard(self, resource_type: str, name: str) -> None:
        self.cloud._mutate()
        self.cloud._require_row(resource_type, name)
        if self.cloud.fail_all_creates:
            raise _error("ResourceLimitExceeded", f"insufficient capacity creating {name}")


# ---------------------------------------------------------------------------
# SageMaker
# ---------------------------------------------------------------------------


class _Logs(_Client):
    service = "logs"

    def describe_log_streams(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_log_streams", kw)
        if self.cloud.logs_error is not None:
            raise self.cloud.logs_error
        group = kw["logGroupName"]
        prefix = "/aws/sagemaker/Endpoints/"
        streams = self.cloud.endpoint_log_streams.get(group.removeprefix(prefix))
        if streams is None:
            raise _error("ResourceNotFoundException", "The specified log group does not exist.")
        return {"logStreams": [{"logStreamName": n} for n in streams[: kw.get("limit", 50)]]}


class _SageMaker(_Client):
    service = "sagemaker"

    def _tag(self, arn: str, tags: list[dict[str, str]] | None) -> None:
        self.cloud.tags[arn] = {t["Key"]: t["Value"] for t in tags or []}

    def create_model(self, **kw: Any) -> dict[str, Any]:
        self._call("create_model", kw)
        name = kw["ModelName"]
        self._create_guard("sagemaker_model", name)
        if name in self.cloud.models:
            raise _error("ValidationException", f"Cannot create already existing model {name}")
        arn = self.cloud.arn("model", name)
        self.cloud.models[name] = {**kw, "ModelArn": arn}
        self._tag(arn, kw.get("Tags"))
        self.cloud.calls.append(("create", name))
        return {"ModelArn": arn}

    def describe_model(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_model", kw)
        model = self.cloud.models.get(kw["ModelName"])
        if model is None:
            raise _not_found_sm("model", self.cloud.arn("model", kw["ModelName"]))
        return {k: v for k, v in model.items() if k != "Tags"}

    def delete_model(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_model", kw)
        self.cloud._mutate()
        name = kw["ModelName"]
        if name in self.cloud.fail_delete:
            raise _error("InternalFailure", f"delete of {name} failed", 500)
        if name not in self.cloud.models:
            raise _not_found_sm("model", self.cloud.arn("model", name))
        if name in self.cloud.stall_delete:
            return {}  # accepted, but the model stays
        del self.cloud.models[name]
        self.cloud.calls.append(("delete", name))
        return {}

    def create_endpoint_config(self, **kw: Any) -> dict[str, Any]:
        self._call("create_endpoint_config", kw)
        name = kw["EndpointConfigName"]
        if self.cloud.fail_next_endpoint_config:
            self.cloud.fail_next_endpoint_config = False
            raise ValueError(
                "Parameter validation failed: Unknown parameter in ProductionVariants[0]"
            )
        self._create_guard("sagemaker_endpoint_config", name)
        if name in self.cloud.configs:
            raise _error("ValidationException", f"Cannot create already existing config {name}")
        for variant in kw["ProductionVariants"]:
            if variant["ModelName"] not in self.cloud.models:
                raise _error("ValidationException", f"Could not find model {variant['ModelName']}")
        arn = self.cloud.arn("endpoint-config", name)
        self.cloud.configs[name] = {**kw, "EndpointConfigArn": arn}
        self._tag(arn, kw.get("Tags"))
        self.cloud.calls.append(("create", name))
        return {"EndpointConfigArn": arn}

    def describe_endpoint_config(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_endpoint_config", kw)
        config = self.cloud.configs.get(kw["EndpointConfigName"])
        if config is None:
            raise _not_found_sm(
                "endpoint configuration",
                self.cloud.arn("endpoint-config", kw["EndpointConfigName"]),
            )
        return {k: v for k, v in config.items() if k != "Tags"}

    def delete_endpoint_config(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_endpoint_config", kw)
        self.cloud._mutate()
        name = kw["EndpointConfigName"]
        if name in self.cloud.fail_delete:
            raise _error("InternalFailure", f"delete of {name} failed", 500)
        if name not in self.cloud.configs:
            raise _not_found_sm("endpoint configuration", self.cloud.arn("endpoint-config", name))
        if name in self.cloud.stall_delete:
            return {}  # accepted, but the config stays
        del self.cloud.configs[name]
        self.cloud.calls.append(("delete", name))
        return {}

    def create_endpoint(self, **kw: Any) -> dict[str, Any]:
        self._call("create_endpoint", kw)
        name = kw["EndpointName"]
        self._create_guard("sagemaker_endpoint", name)
        if name in self.cloud.endpoints:
            raise _error("ValidationException", f"Cannot create already existing endpoint {name}")
        if kw["EndpointConfigName"] not in self.cloud.configs:
            raise _error("ValidationException", f"Could not find endpoint configuration {name}")
        arn = self.cloud.arn("endpoint", name)
        ready = self.cloud.endpoint_ready_after_describes
        self.cloud.endpoints[name] = {
            "EndpointName": name,
            "EndpointArn": arn,
            "EndpointConfigName": kw["EndpointConfigName"],
            "EndpointStatus": "Creating" if ready else "InService",
            "until_ready": ready,
            "desired": 1,
            "current": 0 if ready else 1,
        }
        if self.cloud.endpoint_creation_time is not None:
            self.cloud.endpoints[name]["CreationTime"] = self.cloud.endpoint_creation_time
        self._tag(arn, kw.get("Tags"))
        self.cloud.calls.append(("create", name))
        return {"EndpointArn": arn}

    def describe_endpoint(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_endpoint", kw)
        name = kw["EndpointName"]
        ep = self.cloud.endpoints.get(name)
        if ep is None:
            raise _not_found_sm("endpoint", self.cloud.arn("endpoint", name))
        if ep["EndpointStatus"] == "Deleting":
            if name in self.cloud.stall_delete:
                pass  # stays Deleting until the stall is cleared
            elif ep.get("linger", 0) <= 0:
                del self.cloud.endpoints[name]
                raise _not_found_sm("endpoint", self.cloud.arn("endpoint", name))
            ep["linger"] -= 1
        elif ep["EndpointStatus"] == "Updating" and ep.get("busy", 0) > 0:
            ep["busy"] -= 1
            if ep["busy"] == 0:
                ep["EndpointStatus"] = "InService"
        elif ep["EndpointStatus"] == "Creating" and ep.get("until_ready", 0) > 0:
            ep["until_ready"] -= 1
            if ep["until_ready"] == 0:
                ep["EndpointStatus"], ep["current"] = "InService", 1
        out = {
            k: ep[k]
            for k in ("EndpointName", "EndpointArn", "EndpointConfigName", "EndpointStatus")
        }
        if ep.get("FailureReason"):
            out["FailureReason"] = ep["FailureReason"]
        if ep.get("CreationTime"):
            out["CreationTime"] = ep["CreationTime"]
        out["ProductionVariants"] = [
            {
                "VariantName": "AllTraffic",
                "DesiredInstanceCount": ep["desired"],
                "CurrentInstanceCount": ep["current"],
            }
        ]
        return out

    def _variant_shape(self, config_name: str) -> Any:
        variant = self.cloud.configs[config_name]["ProductionVariants"][0]
        return variant.get("InstanceType"), json.dumps(variant.get("InstancePools"), sort_keys=True)

    def update_endpoint(self, **kw: Any) -> dict[str, Any]:
        self._call("update_endpoint", kw)
        self.cloud._mutate()
        name = kw["EndpointName"]
        ep = self.cloud.endpoints.get(name)
        if ep is None:
            raise _not_found_sm("endpoint", self.cloud.arn("endpoint", name))
        new = kw["EndpointConfigName"]
        if new not in self.cloud.configs:
            raise _error("ValidationException", f"Could not find endpoint configuration {new}")
        type_change = self._variant_shape(ep["EndpointConfigName"]) != self._variant_shape(new)
        rid = f"endpoint/{name}/variant/AllTraffic"
        if type_change and rid in self.cloud.targets:
            # AWS rejects an instance-type update while the variant is a scalable target.
            raise _error(
                "ValidationException",
                "The variant(s) [AllTraffic] must be deregistered as scalable targets "
                "with AWS Application Auto Scaling before they can be updated",
            )
        if type_change and kw.get("RetainAllVariantProperties"):
            raise _error("ValidationException", "cannot retain variant properties across types")
        self.cloud.calls.append(("update", name))
        mode = self.cloud.update_mode
        if mode == "apply":
            ep["EndpointConfigName"] = new
            ep["EndpointStatus"] = "InService"
        elif mode == "rollback":
            ep["EndpointStatus"] = "InService"  # rolled back: still the old config
        elif mode == "pending":
            ep["EndpointStatus"], ep["pending"] = "Updating", new
        elif mode == "rollback_failed":
            ep["EndpointStatus"] = "UpdateRollbackFailed"
            ep["FailureReason"] = "rollback failed"
        return {"EndpointArn": ep["EndpointArn"]}

    def delete_endpoint(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_endpoint", kw)
        self.cloud._mutate()
        name = kw["EndpointName"]
        if name in self.cloud.fail_delete:
            raise _error("InternalFailure", f"delete of {name} failed", 500)
        ep = self.cloud.endpoints.get(name)
        if ep is None:
            if self.cloud.deny_absent_deletes:
                raise _error(
                    "AccessDeniedException", f"not authorized: sagemaker:DeleteEndpoint {name}", 400
                )
            raise _not_found_sm("endpoint", self.cloud.arn("endpoint", name))
        if self.cloud.busy_for_describes and ep["EndpointStatus"] == "InService":
            ep["EndpointStatus"], ep["busy"] = "Updating", self.cloud.busy_for_describes
            self.cloud.busy_for_describes = 0
        if ep["EndpointStatus"] in ("Deleting", "Updating", "SystemUpdating"):
            raise _error("ValidationException", f"Cannot update in-progress endpoint {name}")
        self.cloud.calls.append(("delete", name))
        if name in self.cloud.stall_delete:
            ep["EndpointStatus"] = "Deleting"
        elif self.cloud.delete_lingers_describes:
            ep["EndpointStatus"], ep["linger"] = "Deleting", self.cloud.delete_lingers_describes
        else:
            del self.cloud.endpoints[name]
        return {}

    def list_tags(self, **kw: Any) -> dict[str, Any]:
        self._call("list_tags", kw)
        tags = self.cloud.tags.get(kw["ResourceArn"], {})
        return {"Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}

    def list_endpoints(self, **kw: Any) -> dict[str, Any]:
        """Paged by ``MaxResults``; ``NextToken`` is the index of the next name."""
        self._call("list_endpoints", kw)
        contains = kw.get("NameContains", "")
        status = kw.get("StatusEquals")
        names = sorted(
            n
            for n, ep in self.cloud.endpoints.items()
            if contains in n and status in (None, ep["EndpointStatus"])
        )
        start = int(kw.get("NextToken") or 0)
        size = int(kw.get("MaxResults") or 100)
        page = names[start : start + size]
        out: dict[str, Any] = {"Endpoints": [{"EndpointName": n} for n in page]}
        if start + size < len(names):
            out["NextToken"] = str(start + size)
        return out


# ---------------------------------------------------------------------------
# Application Auto Scaling
# ---------------------------------------------------------------------------


def _no_target(resource_id: str) -> ClientError:
    return _error("ObjectNotFoundException", f"No scalable target registered for {resource_id}")


class _AutoScaling(_Client):
    service = "application-autoscaling"

    def register_scalable_target(self, **kw: Any) -> dict[str, Any]:
        self._call("register_scalable_target", kw)
        self.cloud._mutate()
        rid = kw["ResourceId"]
        name = self.cloud.target_name(rid)
        if self.cloud.enforce_registration and name == rid:
            raise RegistryBeforeCreateViolation(
                f"scalable target {rid} created before registration"
            )
        if self.cloud.fail_all_creates:
            raise _error("ValidationException", f"insufficient capacity registering {rid}")
        endpoint = rid.split("/")[1]
        if endpoint not in self.cloud.endpoints:
            raise _error("ValidationException", f"Endpoint {endpoint} does not exist")
        self.cloud.targets[rid] = dict(kw)
        self.cloud.calls.append(("create", name))
        return {"ScalableTargetARN": f"arn:aws:application-autoscaling:::scalable-target/{rid}"}

    def describe_scalable_targets(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_scalable_targets", kw)
        rids = kw.get("ResourceIds") or list(self.cloud.targets)
        return {"ScalableTargets": [self.cloud.targets[r] for r in rids if r in self.cloud.targets]}

    def deregister_scalable_target(self, **kw: Any) -> dict[str, Any]:
        self._call("deregister_scalable_target", kw)
        self.cloud._mutate()
        rid = kw["ResourceId"]
        name = self.cloud.target_name(rid)
        if name in self.cloud.fail_delete:
            raise _error("InternalServiceException", f"deregister of {rid} failed", 500)
        if rid not in self.cloud.targets:
            raise _no_target(rid)
        if name in self.cloud.stall_delete:
            return {}  # accepted, but the target stays
        del self.cloud.targets[rid]
        for key in [k for k in self.cloud.policies if k[0] == rid]:
            del self.cloud.policies[key]
        self.cloud.calls.append(("delete", name))
        return {}

    def put_scaling_policy(self, **kw: Any) -> dict[str, Any]:
        self._call("put_scaling_policy", kw)
        self.cloud._mutate()
        rid = kw["ResourceId"]
        if rid not in self.cloud.targets:
            raise _no_target(rid)
        digest = hashlib.sha256(f"{rid}/{kw['PolicyName']}".encode()).hexdigest()[:12]
        arn = (
            f"arn:aws:autoscaling:{self.cloud.region}:{self.cloud.account}:scalingPolicy:"
            f"{digest}:resource/sagemaker/{rid}:policyName/{kw['PolicyName']}"
        )
        self.cloud.policies[(rid, kw["PolicyName"])] = {**kw, "PolicyARN": arn}
        self.cloud.calls.append(("update", kw["PolicyName"]))
        return {"PolicyARN": arn, "Alarms": []}

    def describe_scaling_policies(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_scaling_policies", kw)
        rid = kw.get("ResourceId")
        wanted = set(kw.get("PolicyNames") or [])
        found = [
            p
            for (r, n), p in self.cloud.policies.items()
            if (rid is None or r == rid) and (not wanted or n in wanted)
        ]
        return {"ScalingPolicies": found}

    def delete_scaling_policy(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_scaling_policy", kw)
        self.cloud._mutate()
        key = (kw["ResourceId"], kw["PolicyName"])
        if key not in self.cloud.policies:
            raise _error("ObjectNotFoundException", f"No scaling policy found {kw['PolicyName']}")
        del self.cloud.policies[key]
        self.cloud.calls.append(("delete", kw["PolicyName"]))
        return {}


# ---------------------------------------------------------------------------
# CloudWatch
# ---------------------------------------------------------------------------


class _CloudWatch(_Client):
    service = "cloudwatch"

    def put_metric_alarm(self, **kw: Any) -> dict[str, Any]:
        self._call("put_metric_alarm", kw)
        name = kw["AlarmName"]
        self._create_guard("cloudwatch_alarm", name)
        arn = self.cloud.arn("alarm", name)
        self.cloud.alarms[name] = {**kw, "AlarmArn": arn}
        self.cloud.tags[arn] = {t["Key"]: t["Value"] for t in kw.get("Tags") or []}
        self.cloud.calls.append(("create", name))
        return {}

    def describe_alarms(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_alarms", kw)
        names = kw.get("AlarmNames") or list(self.cloud.alarms)
        return {"MetricAlarms": [self.cloud.alarms[n] for n in names if n in self.cloud.alarms]}

    def delete_alarms(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_alarms", kw)
        self.cloud._mutate()
        for name in kw["AlarmNames"]:
            if name in self.cloud.fail_delete:
                raise _error("InternalServiceFault", f"delete of {name} failed", 500)
        for name in kw["AlarmNames"]:
            if name in self.cloud.stall_delete:
                continue  # accepted, but the alarm stays
            if self.cloud.alarms.pop(name, None) is not None:
                self.cloud.calls.append(("delete", name))
        return {}

    def list_tags_for_resource(self, **kw: Any) -> dict[str, Any]:
        self._call("list_tags_for_resource", kw)
        tags = self.cloud.tags.get(kw["ResourceARN"], {})
        return {"Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}

    def get_metric_statistics(self, **kw: Any) -> dict[str, Any]:
        self._call("get_metric_statistics", kw)
        stat = kw["Statistics"][0]
        if kw.get("MetricName") == "ApproximateBacklogSize":
            if self.cloud.backlog_unreadable:
                raise _error("AccessDenied", "no cloudwatch read", 403)
            backlog = self.cloud.async_backlog
            return {"Datapoints": [] if backlog is None else [{stat: backlog}]}
        return {"Datapoints": [{stat: self.cloud.quota_usage}] if self.cloud.quota_usage else []}


# ---------------------------------------------------------------------------
# S3 and the async runtime
# ---------------------------------------------------------------------------


class _Body:
    def __init__(self, data: bytes) -> None:
        self._io = io.BytesIO(data)

    def read(self) -> bytes:
        return self._io.read()


class _S3(_Client):
    service = "s3"

    def head_object(self, **kw: Any) -> dict[str, Any]:
        self._call("head_object", kw)
        if (kw["Bucket"], kw["Key"]) not in self.cloud.objects:
            raise _error("404", "Not Found", 404, "HeadObject")
        return {"ContentLength": len(self.cloud.objects[(kw["Bucket"], kw["Key"])])}

    def get_object(self, **kw: Any) -> dict[str, Any]:
        self._call("get_object", kw)
        data = self.cloud.objects.get((kw["Bucket"], kw["Key"]))
        if data is None:
            raise _error("NoSuchKey", "The specified key does not exist.", 404, "GetObject")
        return {"Body": _Body(data), "ContentLength": len(data)}


def _split(uri: str) -> tuple[str, str]:
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    return bucket, key


class _Runtime(_Client):
    service = "sagemaker-runtime"

    def invoke_endpoint_async(self, **kw: Any) -> dict[str, Any]:
        self._call("invoke_endpoint_async", kw)
        cloud = self.cloud
        if cloud.invoke_error is not None:
            err, cloud.invoke_error = cloud.invoke_error, None
            raise err
        name = kw["EndpointName"]
        ep = cloud.endpoints.get(name)
        if ep is None or ep["EndpointStatus"] not in ("InService", "Updating"):
            raise _error(
                "ValidationError", f"Endpoint {name} of account {cloud.account} not found.", 400
            )
        out_cfg = cloud.configs[ep["EndpointConfigName"]]["AsyncInferenceConfig"]["OutputConfig"]
        ext = kw.get("S3OutputPathExtension")
        suffix = (f"{ext}/" if ext else "") + kw.get("Filename", f"{kw['InferenceId']}.out")
        output = out_cfg["S3OutputPath"] + suffix
        failure = out_cfg["S3FailurePath"] + suffix
        if cloud.invocation_mode == "succeed":
            cloud.objects[_split(output)] = json.dumps({"inferenceId": kw["InferenceId"]}).encode()
        elif cloud.invocation_mode == "fail":
            cloud.objects[_split(failure)] = b"model error"
        if cloud.lose_next_answer:
            cloud.lose_next_answer = False
            raise ReadTimeoutError(
                endpoint_url=f"https://runtime.sagemaker.{cloud.region}.amazonaws.com"
            )
        return {
            "InferenceId": kw["InferenceId"],
            "OutputLocation": output,
            "FailureLocation": failure,
        }


# ---------------------------------------------------------------------------
# Service Quotas and the Price List
# ---------------------------------------------------------------------------

_QUOTA_TYPES = ("ml.g5.xlarge", "ml.g6.xlarge", "ml.m5.xlarge", "ml.inf2.xlarge")


class _ServiceQuotas(_Client):
    service = "service-quotas"

    def list_service_quotas(self, **kw: Any) -> dict[str, Any]:
        self._call("list_service_quotas", kw)
        if self.cloud.quota_unreadable:
            raise _error("AccessDeniedException", "not authorized", 400)
        quotas = []
        for i, t in enumerate(_QUOTA_TYPES):
            quota: dict[str, Any] = {
                "ServiceCode": "sagemaker",
                "QuotaName": f"{t} for endpoint usage",
                "QuotaCode": f"L-{i:08d}",
                "Value": float(self.cloud.quota_by_type.get(t, self.cloud.endpoint_quota)),
            }
            if self.cloud.quota_has_usage_metric:
                quota["UsageMetric"] = {
                    "MetricNamespace": "AWS/Usage",
                    "MetricName": "ResourceCount",
                    "MetricDimensions": {"Service": "SageMaker", "Resource": t},
                    "MetricStatisticRecommendation": "Maximum",
                }
            quotas.append(quota)
        return {"Quotas": quotas}


class _Pricing(_Client):
    service = "pricing"

    def get_products(self, **kw: Any) -> dict[str, Any]:
        self._call("get_products", kw)
        fields = {f["Field"]: f["Value"] for f in kw.get("Filters", [])}
        price = self.cloud.prices.get(
            (fields.get("regionCode", ""), fields.get("instanceName", ""))
        )
        if price is None:
            return {"PriceList": []}
        product = {
            "product": {
                "attributes": {
                    "usagetype": f"EU-Host:{fields['instanceName']}",
                    "instanceName": fields["instanceName"],
                }
            },
            "terms": {
                "OnDemand": {
                    "T1": {"priceDimensions": {"D1": {"pricePerUnit": {"USD": f"{price:.4f}"}}}}
                }
            },
        }
        return {"PriceList": [json.dumps(product)]}


# ---------------------------------------------------------------------------
# Registry and routing
# ---------------------------------------------------------------------------


class _Registry:
    """``RuntimeResourceRegistry``'s ``register_platform``/``deregister_platform``."""

    def __init__(self, cloud: SageMakerFakeCloud) -> None:
        self.cloud = cloud

    def register_platform(
        self, *, service: str, resource_type: Any, physical_id: str, **kw: Any
    ) -> dict[str, Any]:
        self.cloud._mutate()
        rt = getattr(resource_type, "value", resource_type)
        self.cloud.registry_calls.append(
            {"service": service, "resource_type": rt, "physical_id": physical_id, **kw}
        )
        self.cloud.calls.append(("register", physical_id))
        self.cloud.registry[(rt, physical_id)] = RegistryRow(
            resource_type=rt,
            physical_id=physical_id,
            parent_entity_id=kw.get("parent_entity_id", ""),
            extra={k: str(v) for k, v in (kw.get("extra") or {}).items()},
        )
        return {}

    def deregister_platform(self, *, service: str, resource_type: Any, physical_id: str) -> None:
        del service
        self.cloud._mutate()
        rt = getattr(resource_type, "value", resource_type)
        self.cloud.calls.append(("deregister", physical_id))
        self.cloud.registry.pop((rt, physical_id), None)


class _Routing:
    """The runtime table's routing switch, as the harness sees it."""

    def __init__(self, cloud: SageMakerFakeCloud) -> None:
        self.cloud = cloud

    def stop(self, deployment: DeploymentRecord) -> None:
        self.cloud._mutate()
        self.cloud.calls.append(("update", deployment.physical_names["endpointName"]))
        self.cloud.stopped.add(deployment.deployment_id)

    def is_stopped(self, deployment: DeploymentRecord) -> bool:
        return deployment.deployment_id in self.cloud.stopped
