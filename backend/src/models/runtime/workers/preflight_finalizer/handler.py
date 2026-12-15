"""``modelctl-preflight-finalizer``.

The trusted end of ``modelctl-preflight``. The staging build is the only component that calls
the Hub, but what it writes is data, not authority: this finalizer decides what is recorded.

* ``vet``: the ``VET_ONLY`` build succeeded. Check it ran in the staging project as this run's
  role, read ``models-staging/<runId>/result.json``, require it to describe exactly the
  preflight's repo, commit and profile, and for a catalog entry require its file list and
  hashes to equal the reviewed entry's. Then finish the preflight ``passed`` or ``refused``.
* ``token``: the ``TOKEN_CHECK`` build succeeded. Record ``valid`` or ``invalid`` and the
  non-secret facts, for the current check only.
* ``fail``: the workflow caught an error. Record ``failed`` (vet) or ``invalid`` (token) with
  the build's typed code when it wrote one, such as ``GATED_ACCESS_DENIED`` with its steps.

Every action deletes the run's ephemeral role last; if that fails the registry row stays and
the sweeper removes the role.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

from ...errors import ErrorCode
from ...hf_catalog import ImportModel
from ...hub_catalog import import_entry
from ...infra.build_aws import ArtifactObjects, CodeBuildBuilds, LambdaRoleManagerClient
from ...infra.runtime_table import RuntimeTable
from ...state.bundle import build_role_name, staging_result_key
from ...state.enums import HubTokenStatus, PreflightStatus
from ...state.preflight import Preflight

__all__ = ["PreflightFinalizer", "PreflightSettings", "handler"]

logger = Logger()
_SUCCEEDED = "SUCCEEDED"


class _Rejected(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class PreflightSettings:
    resource_prefix: str
    environment: str
    partition: str
    account_id: str
    bucket: str
    staging_project_name: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> PreflightSettings:
        return cls(
            resource_prefix=env["RESOURCE_PREFIX"],
            environment=env["ENVIRONMENT"],
            partition=env.get("AWS_PARTITION", "aws"),
            account_id=env["MODELCTL_ACCOUNT_ID"],
            bucket=env["MODELCTL_ARTIFACTS_BUCKET"],
            staging_project_name=env["MODELCTL_STAGING_PROJECT_NAME"],
        )

    def role(self, run_id: str) -> tuple[str, str]:
        name = build_role_name(self.resource_prefix, self.environment, run_id)
        return name, f"arn:{self.partition}:iam::{self.account_id}:role/{name}"


@dataclass
class PreflightFinalizer:
    table: RuntimeTable
    objects: ArtifactObjects
    builds: CodeBuildBuilds
    roles: Any
    settings: PreflightSettings
    catalog: Callable[[str, str], ImportModel | None] = field(default=import_entry)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    # -- shared ------------------------------------------------------------------

    def _verified_result(self, run_id: str, build_id: str, mode: str) -> dict[str, Any]:
        _, role_arn = self.settings.role(run_id)
        build = self.builds.get(build_id) if build_id else None
        if build is None:
            raise _Rejected(ErrorCode.BUILD_FAILED.value, f"no build {build_id!r}")
        if build.get("buildStatus") != _SUCCEEDED:
            raise _Rejected(
                ErrorCode.BUILD_FAILED.value, f"build {build_id} is {build.get('buildStatus')}"
            )
        if build.get("projectName") != self.settings.staging_project_name:
            raise _Rejected(
                ErrorCode.BUILD_FAILED.value, f"build {build_id} ran in another project"
            )
        if build.get("serviceRole") != role_arn:
            raise _Rejected(ErrorCode.BUILD_FAILED.value, f"build {build_id} ran as another role")
        result = self.objects.get_json(staging_result_key(run_id))
        if result is None or result.get("runId") != run_id or result.get("mode") != mode:
            raise _Rejected(ErrorCode.BUILD_FAILED.value, f"no {mode} result for run {run_id}")
        if result.get("status") != "succeeded":
            raise _Rejected(
                str(result.get("errorCode") or "BUILD_FAILED"), str(result.get("message") or "")
            )
        return result

    def _failure_detail(self, run_id: str, event: Mapping[str, Any]) -> tuple[str, str]:
        """The build's own typed failure when it wrote one, else the workflow's error."""
        try:
            written = self.objects.get_json(staging_result_key(run_id))
        except Exception as exc:  # noqa: BLE001 — only enriches the message
            logger.warning("preflight result unreadable", extra={"error": str(exc)[:300]})
            written = None
        if written and written.get("runId") == run_id and written.get("status") == "failed":
            return str(written.get("errorCode") or "BUILD_FAILED"), str(
                written.get("message") or ""
            )
        error = event.get("error") or {}
        return (
            ErrorCode.BUILD_FAILED.value,
            f"{error.get('Error') or 'failed'} {error.get('Cause') or ''}".strip(),
        )

    def _delete_role(self, run_id: str) -> None:
        name, _ = self.settings.role(run_id)
        try:
            self.roles.delete(name)
        except Exception:  # noqa: BLE001 — the registry row stays, so the sweeper deletes it
            logger.exception("ephemeral preflight role not deleted", extra={"role_name": name})

    # -- VET_ONLY ----------------------------------------------------------------

    def vet(self, event: Mapping[str, Any]) -> dict[str, Any]:
        pid, run_id = str(event["preflightId"]), str(event["runId"])
        preflight = self._preflight(pid, run_id)
        try:
            result = self._verified_result(run_id, str(event.get("buildId") or ""), "vet-only")
            self._check_binding(preflight, result)
        except _Rejected as exc:
            return self._finish_vet(preflight, PreflightStatus.FAILED, {}, exc.code, exc.message)
        redacted = _redact(result)
        if result.get("passed") is True:
            return self._finish_vet(preflight, PreflightStatus.PASSED, redacted, None, None)
        refusals = redacted.get("refusals") or []
        code = str((refusals[0] if refusals else {}).get("code") or "VETTING_REFUSED")
        message = (
            "; ".join(str(r.get("message")) for r in refusals[:5]) or "vetting refused the model"
        )
        return self._finish_vet(preflight, PreflightStatus.REFUSED, redacted, code, message)

    def _preflight(self, pid: str, run_id: str) -> Preflight:
        preflight = self.table.get_preflight(pid)
        if preflight is None or preflight.run_id != run_id:
            raise ValueError(f"no preflight {pid} for run {run_id}")
        return preflight

    def _check_binding(self, preflight: Preflight, result: Mapping[str, Any]) -> None:
        b = preflight.binding
        for name, want in (("repo", b.repo), ("revision", b.revision), ("profile", b.profile)):
            if result.get(name) != want:
                raise _Rejected(
                    ErrorCode.BUILD_FAILED.value,
                    f"the result is for {name} {result.get(name)!r}, not {want!r}",
                )
        if b.admin_import or result.get("passed") is not True:
            return
        entry = self.catalog(b.repo, b.variant)
        if entry is None or entry.revision != b.revision:
            raise _Rejected(
                "PREFLIGHT_MISMATCH",
                f"{b.repo}#{b.variant} at {b.revision} is no longer in the catalog",
            )
        _same_files(entry.files, result.get("files") or [], "")
        # Each companion the entry reviews must be in the result at its pinned commit, with
        # the pinned files, and nothing else may be: a result cannot add a repository.
        got_companions = {
            (c.get("repo"), c.get("revision"), c.get("mount")): c
            for c in result.get("companions") or []
        }
        want_companions = {(c.repo, c.revision, c.mount): c for c in entry.companions}
        if set(got_companions) != set(want_companions):
            raise _Rejected(
                "PREFLIGHT_MISMATCH",
                "the vetted companions differ from the reviewed catalog entry: "
                f"{sorted(map(str, set(got_companions) ^ set(want_companions)))[:3]}",
            )
        for key, c in want_companions.items():
            _same_files(c.files, got_companions[key].get("files") or [], f"{c.repo}: ")

    def _finish_vet(
        self,
        preflight: Preflight,
        status: PreflightStatus,
        result: dict[str, Any],
        code: str | None,
        message: str | None,
    ) -> dict[str, Any]:
        stored = self.table.finish_preflight(
            preflight.preflight_id,
            run_id=preflight.run_id,
            status=status,
            result=result,
            error_code=code,
            message=message,
            now=self.clock(),
        )
        self._delete_role(preflight.run_id)
        logger.info(
            "preflight finished",
            extra={
                "preflight_id": preflight.preflight_id,
                "status": stored.status.value,
                "code": code,
            },
        )
        return {"status": stored.status.value, "errorCode": code}

    # -- TOKEN_CHECK -------------------------------------------------------------

    def token(self, event: Mapping[str, Any]) -> dict[str, Any]:
        run_id = str(event["runId"])
        try:
            result = self._verified_result(run_id, str(event.get("buildId") or ""), "token-check")
        except _Rejected as exc:
            return self._finish_token(
                run_id, HubTokenStatus.INVALID, f"the token check failed: {exc.message}"[:500], {}
            )
        valid = result.get("valid") is True
        facts = _token_facts(result.get("facts") or {})
        reason = None if valid else str(result.get("reason") or "the token was refused")
        return self._finish_token(
            run_id, HubTokenStatus.VALID if valid else HubTokenStatus.INVALID, reason, facts
        )

    def _finish_token(
        self, run_id: str, status: HubTokenStatus, reason: str | None, facts: dict[str, Any]
    ) -> dict[str, Any]:
        current = self.table.finish_hub_token(
            run_id=run_id, status=status, reason=reason, facts=facts, now=self.clock()
        )
        self._delete_role(run_id)
        logger.info("hub token check finished", extra={"status": status.value, "current": current})
        return {"status": status.value, "current": current}

    # -- failure -----------------------------------------------------------------

    def fail(self, event: Mapping[str, Any]) -> dict[str, Any]:
        run_id = str(event["runId"])
        code, message = self._failure_detail(run_id, event)
        if event.get("mode") == "token-check":
            return self._finish_token(
                run_id,
                HubTokenStatus.INVALID,
                f"the token check failed: {code} {message}"[:500],
                {},
            )
        preflight = self._preflight(str(event["preflightId"]), run_id)
        return self._finish_vet(preflight, PreflightStatus.FAILED, {}, code, message[:1000])


def _same_files(want_files: Any, got_files: Any, label: str) -> None:
    want = {f.file: (f.sha256, f.size) for f in want_files}
    got = {f["file"]: (f.get("sha256"), f.get("size")) for f in got_files}
    if want != got:
        differ = sorted(set(want) ^ set(got)) or sorted(k for k in want if want[k] != got.get(k))
        raise _Rejected(
            ErrorCode.HASH_MISMATCH.value,
            f"the vetted files differ from the reviewed catalog entry: {label}{differ[:5]}",
        )


_RESULT_KEYS = (
    "repo",
    "revision",
    "profile",
    "rulesVersion",
    "passed",
    "license",
    "gated",
    "files",
    "weightBytes",
    "fit",
    "refusals",
    "tokenUsed",
)
_FILE_KEYS = ("file", "size", "lfs", "sha256", "git_sha1")
_REFUSAL_KEYS = ("code", "rule", "message", "help")


def _redact(result: Mapping[str, Any]) -> dict[str, Any]:
    """Only the fields the API and UI show; anything else the build wrote is dropped."""
    out = {k: result[k] for k in _RESULT_KEYS if k in result}
    out["files"] = [{k: f[k] for k in _FILE_KEYS if k in f} for f in result.get("files") or []]
    out["refusals"] = [
        {k: r[k] for k in _REFUSAL_KEYS if k in r} for r in result.get("refusals") or []
    ]
    # A companion repository vetted with the model (a ControlNet beside its base).
    companions = [
        {
            **{k: c[k] for k in ("repo", "revision", "mount", "license", "weightBytes") if k in c},
            "files": [{k: f[k] for k in _FILE_KEYS if k in f} for f in c.get("files") or []],
        }
        for c in result.get("companions") or []
        if isinstance(c, dict)
    ]
    if companions:
        out["companions"] = companions
    # An embedding profile's vector width (tei-async): an integer or nothing.
    dim = result.get("embeddingDim")
    if isinstance(dim, int) and not isinstance(dim, bool) and 0 < dim <= 65_536:
        out["embeddingDim"] = dim
    # A vision profile's task and label count (onnx-vision-lambda), only in the known shape.
    vision = result.get("vision")
    if isinstance(vision, dict):
        task, labels = vision.get("task"), vision.get("numLabels")
        if (
            task in ("image-classification", "object-detection")
            and isinstance(labels, int)
            and not isinstance(labels, bool)
            and 0 < labels <= 100_000
        ):
            out["vision"] = {"task": task, "numLabels": labels}
    # A text-generation profile's context length (vllm-async): an integer or nothing.
    text = result.get("text")
    if isinstance(text, dict):
        length = text.get("contextLength")
        if isinstance(length, int) and not isinstance(length, bool) and 0 < length <= 10_000_000:
            out["text"] = {"contextLength": length}
    # A segmentation profile's family (sam-async): sam2 or sam3, nothing else.
    seg = result.get("segmentation")
    if isinstance(seg, dict) and seg.get("family") in ("sam2", "sam3"):
        out["segmentation"] = {"family": seg["family"]}
    # An upscaling profile's family (seedvr-async): seedvr2, nothing else.
    up = result.get("upscale")
    if isinstance(up, dict) and up.get("family") == "seedvr2":
        out["upscale"] = {"family": "seedvr2"}
    return out


def _token_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    keep = ("account", "fineGrained", "canReadGatedRepos", "forbiddenPermissions")
    return {k: facts[k] for k in keep if k in facts}


_finalizer: PreflightFinalizer | None = None


def finalizer() -> PreflightFinalizer:
    global _finalizer
    if _finalizer is None:
        env = os.environ
        settings = PreflightSettings.from_env(env)
        _finalizer = PreflightFinalizer(
            table=RuntimeTable(env["MODELS_RUNTIME_TABLE_NAME"]),
            objects=ArtifactObjects(settings.bucket),
            builds=CodeBuildBuilds(),
            roles=LambdaRoleManagerClient(env["MODELCTL_BUILD_ROLE_MANAGER_FUNCTION_NAME"]),
            settings=settings,
        )
    return _finalizer


@logger.inject_lambda_context(log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    action = event.get("action") if isinstance(event, dict) else None
    if action == "vet":
        return finalizer().vet(event)
    if action == "token":
        return finalizer().token(event)
    if action == "fail":
        return finalizer().fail(event)
    raise ValueError(f"preflight finalizer: unknown action {action!r}")
