"""The ``agents-runtime`` identity is retired (check first).

The gateway calls Media Lake with its own OAuth token and the
custom authorizer takes identity from the run. Nothing may still speak as
``agents-runtime`` through the custom authorizer:

- the interceptor and the runtime container sources never contain the string
  ``agents-runtime`` (a literal or a constant);
- the old interceptor directory is gone;
- PlatformSeeder writes no ``SERVICE#agents-runtime`` record;
- the IAM strategy has no ``_resolve_gateway_actor`` header path.

The sources are found from the agents stack itself (the interceptor's
``entry=`` and the seeder directory), and every root must exist, so a moved
directory fails the check instead of passing it vacuously.

The AWS_IAM ``agents-runtime`` *principal* on the run-context routes (the runtime role,
mapped in the agents Lambda) is a different thing and stays (CON
``existing_service_identities``).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STACK = REPO / "infra" / "constructs" / "domain" / "agents_service.py"
OLD_INTERCEPTOR = REPO / "infra" / "custom_resources" / "agent_gateway_interceptor"
IAM_STRATEGY = (
    REPO / "backend" / "src" / "auth" / "custom_authorizer" / "strategies" / "iam_strategy.py"
)
NAME = "agents-runtime"


def _interceptor_root() -> Path:
    stack = STACK.read_text()
    match = re.search(r'entry="(backend/src/agents/workers/gateway_interceptor[^"]*)"', stack)
    assert match, "the agents stack names no interceptor entry"
    return REPO / match.group(1)


def _seeder_root() -> Path:
    stack = STACK.read_text()
    assert '"custom_resources" / "platform_seeder"' in stack, (
        "the agents stack names no seeder directory"
    )
    return REPO / "infra" / "custom_resources" / "platform_seeder"


def _runtime_root() -> Path:
    base = REPO / "extensions" / "agents" / "interface-agent"
    versions = sorted(
        (p for p in base.iterdir() if p.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+", p.name)),
        key=lambda p: tuple(int(x) for x in p.name.split(".")),
    )
    assert versions, "no interface-agent runtime version"
    return versions[-1] / "src"


def _sources(root: Path) -> list[Path]:
    assert root.is_dir(), f"{root} does not exist"
    files = [p for p in root.rglob("*.py") if "__pycache__" not in p.parts]
    assert files, f"{root} has no sources"
    return files


def test_no_agents_runtime_in_the_interceptor_or_the_runtime():
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for root in (_interceptor_root(), _runtime_root())
        for p in _sources(root)
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if NAME in line
    ]
    assert offenders == []


def test_the_old_interceptor_is_gone():
    assert not OLD_INTERCEPTOR.exists()


def test_the_seeder_writes_no_agents_runtime_record():
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for p in _sources(_seeder_root())
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if re.search(r"put_item|PutItem", line)
        and "SERVICE#" in "".join(p.read_text().splitlines()[n - 6 : n + 6])
    ]
    assert offenders == []


def test_the_iam_strategy_has_no_gateway_header_path():
    assert IAM_STRATEGY.is_file()
    assert "_resolve_gateway_actor" not in IAM_STRATEGY.read_text()
