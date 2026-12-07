"""Read-only AWS CLI access for ``validate-config.py`` and ``network-discover.py``.

Both scripts go through the AWS CLI (not boto3) so they work with whatever the CLI is
configured for: the default credential chain, ``AWS_PROFILE``, SSO, environment
credentials or an instance role, and ``--profile`` when ``PROFILE=`` is given to make.
Every call is a describe / get / list operation; nothing here changes an account.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
INFRA = REPO / "infra"

_ERROR_RE = re.compile(r"An error occurred \(([^)]+)\)[^:]*:\s*(.*)", re.S)
#: Only these verbs may be run; anything else is a programming error here.
_READ_ONLY = ("describe-", "get-", "list-", "search-", "head-")


class AwsCliError(RuntimeError):
    """A failed AWS CLI call. ``code`` is the AWS error code when the CLI printed one."""

    def __init__(self, command: str, code: str, message: str) -> None:
        super().__init__(f"{command}: {code}: {message}" if code else f"{command}: {message}")
        self.command = command
        self.code = code
        self.message = message


class AwsCliMissing(RuntimeError):
    pass


def kebab(operation: str) -> str:
    """``DescribeVpcs`` -> ``describe-vpcs``."""
    return re.sub(r"(?<!^)(?=[A-Z])", "-", operation).lower()


class AwsCli:
    """Runs ``aws <service> <operation>`` with JSON in and out."""

    def __init__(self, profile: str | None = None, region: str | None = None) -> None:
        self.profile = profile or None
        self.region = region or None
        self.calls: list[str] = []

    def with_region(self, region: str | None) -> AwsCli:
        other = type(self)(self.profile, region)
        other.calls = self.calls
        return other

    def command(
        self, service: str, operation: str, params: dict[str, Any] | None, region: str | None
    ) -> list[str]:
        op = operation if "-" in operation or operation.islower() else kebab(operation)
        if not op.startswith(_READ_ONLY):
            raise ValueError(f"refusing a non-read-only AWS call: {service} {op}")
        cmd = ["aws", service, op, "--output", "json", "--no-cli-pager"]
        if params:
            cmd += ["--cli-input-json", json.dumps(params)]
        if self.profile:
            cmd += ["--profile", self.profile]
        if region or self.region:
            cmd += ["--region", region or self.region or ""]
        return cmd

    def run(
        self,
        service: str,
        operation: str,
        params: dict[str, Any] | None = None,
        *,
        region: str | None = None,
        timeout: int = 60,
    ) -> dict[str, Any]:
        if shutil.which("aws") is None:
            raise AwsCliMissing("the AWS CLI (aws) is not installed or not on PATH")
        cmd = self.command(service, operation, params, region)
        self.calls.append(f"{service} {cmd[2]}")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise AwsCliError(f"{service} {cmd[2]}", "Timeout", f"no answer in {timeout}s") from e
        if proc.returncode != 0:
            stderr = proc.stderr.strip()
            match = _ERROR_RE.search(stderr)
            code, message = (match.group(1), match.group(2).strip()) if match else ("", stderr)
            raise AwsCliError(f"{service} {cmd[2]}", code, message[:500])
        out = proc.stdout.strip()
        return json.loads(out) if out else {}

    def ec2_call(self, region: str | None = None):
        """A ``checks.Call`` over the CLI: ``call("DescribeVpcs", {...})``."""

        def call(operation: str, params: dict[str, Any]) -> dict[str, Any]:
            return self.run("ec2", operation, params, region=region)

        return call

    def configured_region(self) -> str | None:
        """The region the CLI would use (``aws configure get region``), if any."""
        if shutil.which("aws") is None:
            return None
        cmd = ["aws", "configure", "get", "region"]
        if self.profile:
            cmd += ["--profile", self.profile]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return proc.stdout.strip() or None


def import_infra() -> None:
    """Put ``infra/`` on ``sys.path`` so the CDK app's config models and checks import."""
    import sys

    if str(INFRA) not in sys.path:
        sys.path.insert(0, str(INFRA))
