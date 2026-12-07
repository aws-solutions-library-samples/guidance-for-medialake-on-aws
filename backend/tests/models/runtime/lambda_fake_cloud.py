"""A fake Lambda cloud for the ``lambda-container`` driver (conformance harness and unit tests).

The same reasons as :mod:`.sagemaker_fake_cloud` apply: a fresh, isolated cloud per
crash point inside a process that also runs a moto table, plus injected crashes,
capacity and delete failures, throttles and a lost ``Invoke`` answer. moto also has no
``Pending`` state for an image function and no ``LastUpdateStatus`` transitions.

Every call's parameters are validated against the real botocore service model and
errors are real :class:`~botocore.exceptions.ClientError` instances in the shapes AWS
returns (``ResourceNotFoundException``, ``TooManyRequestsException``,
``ResourceConflictException``; S3's 404). The fake enforces registry-before-create
unless ``enforce_registration`` is off.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

import botocore.session
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.validate import validate_parameters

from models.runtime.drivers.base import DeploymentRecord, RegistryRow
from models.runtime.drivers.lambda_container.clients import LambdaClients

from .driver_sdk.fake_cloud import (  # noqa: F401 - SimulatedCrash is re-exported
    FakeCloudBase,
    RegistryBeforeCreateViolation,
    SimulatedCrash,
)

__all__ = ["LambdaFakeCloud", "SimulatedCrash"]

_SESSION = botocore.session.get_session()
_MODELS: dict[str, Any] = {}


def _validate(service: str, method: str, params: dict[str, Any]) -> None:
    model = _MODELS.get(service)
    if model is None:
        model = _MODELS[service] = _SESSION.get_service_model(service)
    operation = model.operation_model(_SESSION_NAMES.get(method) or _camel(method))
    validate_parameters(params, operation.input_shape)


def _camel(method: str) -> str:
    return "".join(part.capitalize() for part in method.split("_"))


#: boto3 method → operation name where the camel-casing differs.
_SESSION_NAMES = {"invoke": "Invoke"}


def _error(code: str, message: str, status: int = 400) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "Op",
    )


def _not_found(what: str) -> ClientError:
    return _error("ResourceNotFoundException", f"{what} not found", 404)


@dataclass(kw_only=True)
class LambdaFakeCloud(FakeCloudBase):
    account: str = "123456789012"
    region: str = "eu-west-1"
    functions: dict[str, dict[str, Any]] = field(default_factory=dict)
    log_groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    objects: dict[tuple[str, str], bytes] = field(default_factory=dict)
    registry_calls: list[dict[str, Any]] = field(default_factory=list)
    api_calls: list[tuple[str, str]] = field(default_factory=list)
    #: every request sent, by method, for assertions on exact parameters
    requests: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    stopped: set[str] = field(default_factory=set)
    # -- behaviour knobs -------------------------------------------------------------
    #: configuration reads a new function stays ``Pending`` before ``Active``
    pending_reads: int = 0
    #: configuration reads an update stays ``InProgress``
    update_reads: int = 0
    #: the next N control-plane calls answer ``TooManyRequestsException``
    throttle_next: int = 0
    lose_next_answer: bool = False
    function_error: bool = False
    unreserved_concurrency: int = 1000

    # -- bookkeeping ---------------------------------------------------------------

    def resource_names(self) -> set[str]:
        return set(self.functions) | set(self.log_groups)

    def function_arn(self, name: str) -> str:
        return f"arn:aws:lambda:{self.region}:{self.account}:function:{name}"

    def clients(self) -> LambdaClients:
        control = _Lambda(self)
        return LambdaClients(
            self.region,
            overrides={"lambda_": control, "invoke": control, "logs": _Logs(self), "s3": _S3(self)},
        )

    @property
    def resource_registry(self) -> _Registry:
        return _Registry(self)

    @property
    def routing(self) -> _Routing:
        return _Routing(self)


class _Client:
    service = ""

    def __init__(self, cloud: LambdaFakeCloud) -> None:
        self.cloud = cloud

    def _call(self, method: str, params: dict[str, Any]) -> None:
        self.cloud.api_calls.append((self.service, method))
        self.cloud.requests.setdefault(method, []).append(dict(params))
        _validate(self.service, method, params)
        if self.service == "lambda" and method != "invoke" and self.cloud.throttle_next > 0:
            self.cloud.throttle_next -= 1
            raise _error("TooManyRequestsException", "Rate exceeded", 429)


# ---------------------------------------------------------------------------
# Lambda
# ---------------------------------------------------------------------------


class _Lambda(_Client):
    service = "lambda"

    def _function(self, name: str) -> dict[str, Any]:
        fn = self.cloud.functions.get(name.split(":")[-1] if name.startswith("arn:") else name)
        if fn is None:
            raise _not_found(f"Function {name}")
        return fn

    def _config(self, fn: dict[str, Any]) -> dict[str, Any]:
        if fn["State"] == "Pending":
            if fn["_pending"] <= 0:
                fn["State"] = "Active"
            else:
                fn["_pending"] -= 1
        if fn["LastUpdateStatus"] == "InProgress":
            if fn["_updating"] <= 0:
                fn["LastUpdateStatus"] = "Successful"
            else:
                fn["_updating"] -= 1
        return dict(fn["latest"]) | {
            "FunctionName": fn["name"],
            "FunctionArn": self.cloud.function_arn(fn["name"]),
            "Version": "$LATEST",
            "State": fn["State"],
            "LastUpdateStatus": fn["LastUpdateStatus"],
            **({"StateReason": fn["StateReason"]} if fn.get("StateReason") else {}),
        }

    def _create_guard(self, resource_type: str, name: str) -> None:
        self.cloud._mutate()
        self.cloud._require_row(resource_type, name)
        if self.cloud.fail_all_creates:
            raise _error("CodeStorageExceededException", f"cannot create {name}")

    def _ready_for_change(self, fn: dict[str, Any]) -> None:
        if fn["State"] == "Pending" or fn["LastUpdateStatus"] == "InProgress":
            raise _error(
                "ResourceConflictException",
                "The operation cannot be performed at this time. An update is in progress",
                409,
            )

    def create_function(self, **kw: Any) -> dict[str, Any]:
        self._call("create_function", kw)
        name = kw["FunctionName"]
        self._create_guard("lambda", name)
        if name in self.cloud.functions:
            raise _error("ResourceConflictException", f"Function already exist: {name}", 409)
        latest = {
            k: v for k, v in kw.items() if k not in ("FunctionName", "Tags", "Code", "Publish")
        }
        self.cloud.functions[name] = {
            "name": name,
            "latest": latest,
            "image": kw["Code"]["ImageUri"],
            "tags": dict(kw.get("Tags") or {}),
            "versions": [],
            "aliases": {},
            "concurrency": None,
            "State": "Pending" if self.cloud.pending_reads else "Active",
            "_pending": self.cloud.pending_reads,
            "LastUpdateStatus": "Successful",
            "_updating": 0,
        }
        self.cloud.calls.append(("create", name))
        return {"FunctionName": name, "State": "Pending"}

    def get_function(self, **kw: Any) -> dict[str, Any]:
        self._call("get_function", kw)
        fn = self._function(kw["FunctionName"])
        out: dict[str, Any] = {
            "Configuration": self._config(fn),
            "Code": {"ImageUri": fn["image"], "RepositoryType": "ECR"},
            "Tags": dict(fn["tags"]),
        }
        if fn["concurrency"] is not None:
            out["Concurrency"] = {"ReservedConcurrentExecutions": fn["concurrency"]}
        return out

    def get_function_configuration(self, **kw: Any) -> dict[str, Any]:
        self._call("get_function_configuration", kw)
        return self._config(self._function(kw["FunctionName"]))

    def update_function_code(self, **kw: Any) -> dict[str, Any]:
        self._call("update_function_code", kw)
        fn = self._function(kw["FunctionName"])
        self._ready_for_change(fn)
        self.cloud._mutate()
        if self.cloud.fail_all_creates:
            raise _error("CodeStorageExceededException", "cannot update code")
        fn["image"] = kw["ImageUri"]
        if kw.get("Architectures"):
            fn["latest"]["Architectures"] = list(kw["Architectures"])
        self._start_update(fn)
        self.cloud.calls.append(("update", fn["name"]))
        return {}

    def update_function_configuration(self, **kw: Any) -> dict[str, Any]:
        self._call("update_function_configuration", kw)
        fn = self._function(kw["FunctionName"])
        self._ready_for_change(fn)
        self.cloud._mutate()
        if self.cloud.fail_all_creates:
            raise _error("CodeStorageExceededException", "cannot update configuration")
        fn["latest"].update({k: v for k, v in kw.items() if k != "FunctionName"})
        self._start_update(fn)
        self.cloud.calls.append(("update", fn["name"]))
        return {}

    def _start_update(self, fn: dict[str, Any]) -> None:
        if self.cloud.update_reads:
            fn["LastUpdateStatus"] = "InProgress"
            fn["_updating"] = self.cloud.update_reads

    def publish_version(self, **kw: Any) -> dict[str, Any]:
        self._call("publish_version", kw)
        fn = self._function(kw["FunctionName"])
        self._ready_for_change(fn)
        self.cloud._mutate()
        if self.cloud.fail_all_creates:
            raise _error("CodeStorageExceededException", "cannot publish")
        snapshot = {"image": fn["image"], **fn["latest"]}
        if fn["versions"] and fn["versions"][-1]["snapshot"] == snapshot:
            last = fn["versions"][-1]  # Lambda returns the last version when nothing changed
            return {"Version": last["Version"], "Description": last["Description"]}
        version = str(len(fn["versions"]) + 1)
        fn["versions"].append(
            {"Version": version, "Description": kw.get("Description", ""), "snapshot": snapshot}
        )
        self.cloud.calls.append(("update", fn["name"]))
        return {"Version": version, "Description": kw.get("Description", "")}

    def list_versions_by_function(self, **kw: Any) -> dict[str, Any]:
        self._call("list_versions_by_function", kw)
        fn = self._function(kw["FunctionName"])
        return {
            "Versions": [{"Version": "$LATEST", "Description": ""}]
            + [{"Version": v["Version"], "Description": v["Description"]} for v in fn["versions"]]
        }

    def _alias(self, fn: dict[str, Any], kw: dict[str, Any]) -> dict[str, Any]:
        if kw["FunctionVersion"] not in {v["Version"] for v in fn["versions"]}:
            raise _not_found(f"Function version {kw['FunctionVersion']}")
        return {
            "Name": kw["Name"],
            "FunctionVersion": kw["FunctionVersion"],
            "Description": kw.get("Description", ""),
            "AliasArn": f"{self.cloud.function_arn(fn['name'])}:{kw['Name']}",
        }

    def create_alias(self, **kw: Any) -> dict[str, Any]:
        self._call("create_alias", kw)
        fn = self._function(kw["FunctionName"])
        self.cloud._mutate()
        if kw["Name"] in fn["aliases"]:
            raise _error("ResourceConflictException", f"Alias already exists: {kw['Name']}", 409)
        fn["aliases"][kw["Name"]] = self._alias(fn, kw)
        self.cloud.calls.append(("update", fn["name"]))
        return dict(fn["aliases"][kw["Name"]])

    def update_alias(self, **kw: Any) -> dict[str, Any]:
        self._call("update_alias", kw)
        fn = self._function(kw["FunctionName"])
        if kw["Name"] not in fn["aliases"]:
            raise _not_found(f"Alias {kw['Name']}")
        self.cloud._mutate()
        fn["aliases"][kw["Name"]] = self._alias(fn, kw)
        self.cloud.calls.append(("update", fn["name"]))
        return dict(fn["aliases"][kw["Name"]])

    def get_alias(self, **kw: Any) -> dict[str, Any]:
        self._call("get_alias", kw)
        fn = self._function(kw["FunctionName"])
        alias = fn["aliases"].get(kw["Name"])
        if alias is None:
            raise _not_found(f"Alias {kw['Name']}")
        return dict(alias)

    def put_function_concurrency(self, **kw: Any) -> dict[str, Any]:
        self._call("put_function_concurrency", kw)
        fn = self._function(kw["FunctionName"])
        self.cloud._mutate()
        fn["concurrency"] = int(kw["ReservedConcurrentExecutions"])
        self.cloud.calls.append(("update", fn["name"]))
        return {"ReservedConcurrentExecutions": fn["concurrency"]}

    def get_function_concurrency(self, **kw: Any) -> dict[str, Any]:
        self._call("get_function_concurrency", kw)
        fn = self._function(kw["FunctionName"])
        return (
            {} if fn["concurrency"] is None else {"ReservedConcurrentExecutions": fn["concurrency"]}
        )

    def delete_function(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_function", kw)
        name = kw["FunctionName"]
        if name not in self.cloud.functions:
            raise _not_found(f"Function {name}")
        self.cloud._mutate()
        if name in self.cloud.fail_delete:
            raise _error("ServiceException", f"cannot delete {name}", 500)
        self.cloud.calls.append(("delete", name))
        if name in self.cloud.stall_delete:
            return {}  # accepted, but the function stays
        del self.cloud.functions[name]
        return {}

    def list_functions(self, **kw: Any) -> dict[str, Any]:
        self._call("list_functions", kw)
        return {"Functions": [{"FunctionName": n} for n in sorted(self.cloud.functions)]}

    def get_account_settings(self, **kw: Any) -> dict[str, Any]:
        self._call("get_account_settings", kw)
        return {
            "AccountLimit": {
                "ConcurrentExecutions": 1000,
                "UnreservedConcurrentExecutions": self.cloud.unreserved_concurrency,
            }
        }

    def invoke(self, **kw: Any) -> dict[str, Any]:
        self._call("invoke", kw)
        fn = self._function(kw["FunctionName"])
        if kw.get("Qualifier") and kw["Qualifier"] not in fn["aliases"]:
            raise _not_found(f"Function {kw['FunctionName']}:{kw['Qualifier']}")
        if self.cloud.lose_next_answer:
            self.cloud.lose_next_answer = False
            raise ReadTimeoutError(endpoint_url=self.cloud.function_arn(fn["name"]))
        if self.cloud.function_error:
            return {
                "StatusCode": 200,
                "FunctionError": "Unhandled",
                "Payload": io.BytesIO(b'{"errorType":"RuntimeError","errorMessage":"boom"}'),
            }
        return {"StatusCode": 200, "Payload": io.BytesIO(b'{"ok":true}')}


# ---------------------------------------------------------------------------
# CloudWatch Logs
# ---------------------------------------------------------------------------


class _Logs(_Client):
    service = "logs"

    def create_log_group(self, **kw: Any) -> dict[str, Any]:
        self._call("create_log_group", kw)
        name = kw["logGroupName"]
        self.cloud._mutate()
        self.cloud._require_row("log_group", name)
        if self.cloud.fail_all_creates:
            raise _error("LimitExceededException", f"cannot create {name}")
        if name in self.cloud.log_groups:
            raise _error("ResourceAlreadyExistsException", f"{name} exists")
        self.cloud.log_groups[name] = {"logGroupName": name, "tags": dict(kw.get("tags") or {})}
        self.cloud.calls.append(("create", name))
        return {}

    def put_retention_policy(self, **kw: Any) -> dict[str, Any]:
        self._call("put_retention_policy", kw)
        group = self.cloud.log_groups.get(kw["logGroupName"])
        if group is None:
            raise _not_found(f"Log group {kw['logGroupName']}")
        self.cloud._mutate()
        group["retentionInDays"] = kw["retentionInDays"]
        return {}

    def describe_log_groups(self, **kw: Any) -> dict[str, Any]:
        self._call("describe_log_groups", kw)
        prefix = kw.get("logGroupNamePrefix", "")
        groups = [
            {k: v for k, v in g.items() if k != "tags"}
            for n, g in sorted(self.cloud.log_groups.items())
            if n.startswith(prefix)
        ]
        return {"logGroups": groups}

    def list_tags_for_resource(self, **kw: Any) -> dict[str, Any]:
        self._call("list_tags_for_resource", kw)
        name = kw["resourceArn"].split(":log-group:", 1)[1]
        group = self.cloud.log_groups.get(name)
        if group is None:
            raise _not_found(f"Log group {name}")
        return {"tags": dict(group["tags"])}

    def delete_log_group(self, **kw: Any) -> dict[str, Any]:
        self._call("delete_log_group", kw)
        name = kw["logGroupName"]
        if name not in self.cloud.log_groups:
            raise _not_found(f"Log group {name}")
        self.cloud._mutate()
        if name in self.cloud.fail_delete:
            raise _error("ServiceUnavailableException", f"cannot delete {name}", 500)
        self.cloud.calls.append(("delete", name))
        if name in self.cloud.stall_delete:
            return {}  # accepted, but the log group stays
        del self.cloud.log_groups[name]
        return {}


# ---------------------------------------------------------------------------
# S3 (the invocation adapter's answer records)
# ---------------------------------------------------------------------------


class _S3(_Client):
    service = "s3"

    def head_object(self, **kw: Any) -> dict[str, Any]:
        self._call("head_object", kw)
        if (kw["Bucket"], kw["Key"]) not in self.cloud.objects:
            raise _error("404", "Not Found", 404)
        return {"ContentLength": len(self.cloud.objects[(kw["Bucket"], kw["Key"])])}

    def put_object(self, **kw: Any) -> dict[str, Any]:
        self._call("put_object", kw)
        body = kw["Body"]
        self.cloud.objects[(kw["Bucket"], kw["Key"])] = (
            body if isinstance(body, bytes) else body.read()
        )
        return {}


# ---------------------------------------------------------------------------
# Registry and routing
# ---------------------------------------------------------------------------


class _Registry:
    def __init__(self, cloud: LambdaFakeCloud) -> None:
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
    def __init__(self, cloud: LambdaFakeCloud) -> None:
        self.cloud = cloud

    def stop(self, deployment: DeploymentRecord) -> None:
        self.cloud._mutate()
        self.cloud.calls.append(("update", deployment.physical_names["functionName"]))
        self.cloud.stopped.add(deployment.deployment_id)

    def is_stopped(self, deployment: DeploymentRecord) -> bool:
        return deployment.deployment_id in self.cloud.stopped
