"""AWS ports of the home location worker (``workers/locations``).

* the satellite manager Lambda, invoked synchronously (it alone holds the provisioning role);
* ``{prefix}-{env}-modelctl-location-manager``, assumed with a ``system.locations`` source
  identity, then the location's model location role assumed from that session;
* the home ``modelctl-status`` bus policy, which the worker alone writes;
* the agent and gateway code, zipped deterministically from the bundle's ``location_code/`` and
  published content-addressed into home's ``layer-artifacts`` bucket (``CODE_ARTIFACT_BUCKET``),
  from which the satellite manager copies it into each satellite's artifact bucket.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from ..foundation.template import CODE_PREFIX
from ..state.location_trust import LocationSessionRequest
from ..workers.locations.flow import AccessDenied
from .location_session import assume_location_session

__all__ = ["AwsPorts"]

_RUNTIME_ROOT = Path(__file__).resolve().parents[1]
_CODE_ROOT = _RUNTIME_ROOT / "location_code"
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
#: Third-party packages the drivers import beyond the Powertools layer (pydantic, Powertools),
#: taken from this worker's own layers so the location runs the versions home runs. boto3 and
#: botocore too: the Lambda runtime's bundled botocore is older than home's and refused
#: ``VariantInstanceProvisionTimeoutInSeconds`` on the first live provision in loc-euc1.
RUNTIME_DEPENDENCIES = (
    "boto3",
    "botocore",
    "s3transfer",
    "jmespath",
    "dateutil",
    "six",
    "yaml",
    "_yaml",
    "jsonschema",
    "jsonschema_specifications",
    "referencing",
    "rpds",
    "attrs",
    "attr",
    "requests",
    "urllib3",
    "idna",
    "certifi",
    "charset_normalizer",
)
_published: dict[str, str] = {}


def _add(zf: zipfile.ZipFile, arcname: str, body: bytes) -> None:
    info = zipfile.ZipInfo(arcname, _ZIP_TIME)
    info.external_attr = 0o644 << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, body)


def _tree(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    )


def _dependency_roots(name: str) -> list[Path]:
    """The package (or module) and its ``.dist-info`` beside it; empty when not installed."""
    spec = importlib.util.find_spec(name)
    if spec is None:
        return []
    if spec.submodule_search_locations:
        pkg = Path(next(iter(spec.submodule_search_locations)))
    elif spec.origin:
        pkg = Path(spec.origin)
    else:
        return []
    norm = name.lower().replace("_", "-")
    infos = [
        d
        for d in sorted(pkg.parent.glob("*.dist-info"))
        if d.name.split("-")[0].lower().replace("_", "-") == norm
    ]
    return [pkg, *infos]


def runtime_layer_zip(
    runtime_root: Path = _RUNTIME_ROOT, dependencies: tuple[str, ...] = RUNTIME_DEPENDENCIES
) -> bytes:
    """A deterministic layer zip: ``python/runtime``, ``python/shared_utilities`` and the deps.

    Same files, same bytes: the key it is published under is its SHA-256.
    """
    import shared_utilities  # noqa: PLC0415 - from this worker's own layer

    roots = [runtime_root, Path(shared_utilities.__file__).resolve().parent]
    for name in dependencies:
        roots.extend(_dependency_roots(name))
    buf = io.BytesIO()
    seen: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root in roots:
            files = [root] if root.is_file() else _tree(root)
            for path in files:
                rel = root.name if root.is_file() else f"{root.name}/{path.relative_to(root)}"
                arcname = f"python/{rel}"
                if arcname in seen:
                    continue
                seen.add(arcname)
                _add(zf, arcname, path.read_bytes())
    return buf.getvalue()


def _zip(package: str) -> bytes:
    """A deterministic zip of one ``location_code`` package: same source, same bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted((_CODE_ROOT / package).rglob("*.py")):
            info = zipfile.ZipInfo(str(path.relative_to(_CODE_ROOT)), _ZIP_TIME)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, path.read_bytes())
    return buf.getvalue()


def _creds(c: dict[str, Any]) -> dict[str, str]:
    return {
        "aws_access_key_id": c["AccessKeyId"],
        "aws_secret_access_key": c["SecretAccessKey"],
        "aws_session_token": c["SessionToken"],
    }


class AwsPorts:
    def __init__(self, env: dict[str, str]) -> None:
        self.env = env
        self._lambda = boto3.client("lambda")
        self._events = boto3.client("events")
        self._ssm = boto3.client("ssm")
        self._invoker: str | None = None

    def satellite_manager(self, payload: dict[str, Any]) -> dict[str, Any]:
        out = self._lambda.invoke(
            FunctionName=self.env["SATELLITE_MANAGER_FUNCTION"],
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        body = json.loads(out["Payload"].read() or b"{}")
        if out.get("FunctionError"):
            raise RuntimeError(f"satellite manager failed: {str(body)[:500]}")
        return body

    def manager_credentials(self, identity: str | None) -> dict[str, str]:
        kwargs: dict[str, Any] = {
            "RoleArn": self.env["LOCATION_MANAGER_ROLE_ARN"],
            "RoleSessionName": "modelctl-locations",
            "DurationSeconds": 900,
        }
        if identity is not None:
            kwargs["SourceIdentity"] = identity
        return _creds(boto3.client("sts").assume_role(**kwargs)["Credentials"])

    def try_assume(self, manager: dict[str, str], kwargs: dict[str, Any]) -> str:
        """``allowed`` or ``refused`` (AccessDenied); anything else is raised."""
        try:
            boto3.client("sts", **manager).assume_role(**kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "AccessDenied":
                return "refused"
            raise
        return "allowed"

    def manager_attempt(self, identity: str) -> str:
        try:
            self.manager_credentials(identity)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("AccessDenied", "ValidationError"):
                return "refused"
            raise
        return "allowed"

    def session_denied(
        self, manager: dict[str, str], kwargs: dict[str, Any], region: str, gateway: str
    ) -> bool:
        """Whether a valid location session is refused a foundation resource (the gateway)."""
        creds = _creds(boto3.client("sts", **manager).assume_role(**kwargs)["Credentials"])
        try:
            boto3.client("lambda", region_name=region, **creds).get_function(FunctionName=gateway)
        except ClientError as exc:
            return exc.response["Error"]["Code"] == "AccessDeniedException"
        return False

    def location_credentials(
        self, request: LocationSessionRequest, manager: dict[str, str]
    ) -> dict[str, str]:
        try:
            return assume_location_session(request, sts=boto3.client("sts", **manager))
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "AccessDenied":
                raise AccessDenied(str(exc)) from exc
            raise

    def invoke_agent(
        self, credentials: dict[str, str], region: str, function: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        # The agent may run a driver call for up to its 300 s timeout; never retry an invoke.
        config = BotoConfig(read_timeout=310, retries={"max_attempts": 1})
        client = boto3.client("lambda", region_name=region, config=config, **credentials)
        out = client.invoke(
            FunctionName=function,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        body = json.loads(out["Payload"].read() or b"{}")
        if out.get("FunctionError"):
            return {"ok": False, "error": {"code": "AGENT_FAILED", "message": str(body)[:500]}}
        return body

    def public_key(self, credentials: dict[str, str], region: str, key_arn: str) -> bytes:
        kms = boto3.client("kms", region_name=region, **credentials)
        return kms.get_public_key(KeyId=key_arn)["PublicKey"]

    def set_status_bus_policy(self, policy: dict[str, Any] | None) -> None:
        bus = self.env["STATUS_BUS_NAME"]
        if policy is not None:
            self._events.put_permission(EventBusName=bus, Policy=json.dumps(policy))
            return
        try:
            self._events.remove_permission(EventBusName=bus, RemoveAllPermissions=True)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise

    def publish_code(self) -> dict[str, str]:
        """Publish once per container: the code cannot change under a running worker."""
        if _published:
            return dict(_published)
        s3, bucket = boto3.client("s3"), self.env["CODE_ARTIFACT_BUCKET"]
        keys = {}
        bodies = {
            "agent": _zip("modelctl_agent"),
            "gateway": _zip("modelctl_gateway"),
            "runtime": runtime_layer_zip(),
        }
        for kind, body in bodies.items():
            key = f"{CODE_PREFIX}{kind}/{hashlib.sha256(body).hexdigest()}.zip"
            try:
                s3.put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*")
            except ClientError as exc:
                # Content-addressed: an existing key already holds these bytes.
                if exc.response["Error"]["Code"] not in ("PreconditionFailed", "412"):
                    raise
            keys[kind] = key
        _published.update(keys)
        return keys

    def start_replication(self, request: dict[str, Any]) -> str:
        out = boto3.client("codebuild").start_build(
            projectName=self.env["REPLICATOR_PROJECT"],
            environmentVariablesOverride=[
                {"name": "REPLICA_REQUEST", "value": json.dumps(request), "type": "PLAINTEXT"}
            ],
        )
        return str(out["build"]["id"])

    def replication_status(self, build_id: str) -> str:
        builds = boto3.client("codebuild").batch_get_builds(ids=[build_id])["builds"]
        return str(builds[0]["buildStatus"]) if builds else "MISSING"

    def replication_result(self, key: str) -> dict[str, Any] | None:
        try:
            body = boto3.client("s3").get_object(Bucket=self.env["ARTIFACTS_BUCKET"], Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        return json.loads(body["Body"].read())

    def home_invoker_role_arn(self) -> str:
        if self._invoker is None:
            name = self.env["GATEWAY_INVOKER_PARAMETER"]
            self._invoker = self._ssm.get_parameter(Name=name)["Parameter"]["Value"]
        return self._invoker
