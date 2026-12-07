"""A node's API key reaches it only through the middleware, and only for declared hosts.

Two static rules, checked across every node because a violation is invisible per
node — it imports, passes its own suite, and deploys:

1. **No node reads Secrets Manager itself.** ``ctx.credentials`` is the only reader:
   it is where parsing, caching, rotation, IAM-propagation retries and — above all —
   registration with the invocation's redactor live. A node that calls
   ``get_secret_value`` holds a value the redactor has never heard of, so it can be
   logged, raised, or written to ``output.json`` in the clear. The deploy step's grant
   is conditioned on the node's own function, so such a call might even work.

2. **Every ``integration_reference`` field declares ``hosts``.** The credential can be
   sent only to those hosts (``ctx.external_http`` refuses anything else), and the
   deploy step refuses to bind a field that names none. A field without them is a
   node that deploys and then cannot use its key.

"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_NODES_ROOT = Path(__file__).resolve().parent.parent
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

#: ``<node>/<version>`` → why it is exempt. Only a published version that predates the
#: middleware credential API and is immutable (pipelines pin it) belongs here, and it
#: must have a successor that follows the rules. No shipped version needs one.
_EXEMPT: dict[str, str] = {}

_SECRETS_MANAGER_READ = re.compile(
    r"""client\(\s*["']secretsmanager["']|get_secret_value\s*\(|GetSecretValueCommand|"""
    r"""SecretsManagerClient"""
)


def _version_dirs() -> list[Path]:
    found: list[Path] = []
    for node_dir in sorted(p for p in _NODES_ROOT.iterdir() if p.is_dir()):
        for version_dir in sorted(p for p in node_dir.iterdir() if p.is_dir()):
            if _VERSION.match(version_dir.name):
                found.append(version_dir)
    return found


def _key(version_dir: Path) -> str:
    return f"{version_dir.parent.name}/{version_dir.name}"


def _sources(version_dir: Path) -> list[Path]:
    src = version_dir / "src"
    if not src.is_dir():
        return []
    return sorted(
        p
        for pattern in ("*.py", "*.ts", "*.mjs", "*.js")
        for p in src.rglob(pattern)
        if "node_modules" not in p.parts and "__pycache__" not in p.parts
    )


def _integration_fields(version_dir: Path) -> list[dict]:
    manifest = version_dir / "node-manifest.json"
    if not manifest.is_file():
        return []
    fields = json.loads(manifest.read_text(encoding="utf-8")).get("fields") or []
    return [f for f in fields if isinstance(f, dict) and f.get("type") == "integration_reference"]


_VERSIONS = [v for v in _version_dirs() if _key(v) not in _EXEMPT]


@pytest.mark.parametrize("version_dir", _VERSIONS, ids=_key)
def test_no_node_reads_secrets_manager_itself(version_dir: Path) -> None:
    offenders = [
        f"{path.relative_to(_NODES_ROOT)}:{lineno}"
        for path in _sources(version_dir)
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _SECRETS_MANAGER_READ.search(line)
    ]
    assert not offenders, (
        "read credentials through ctx.credentials, which registers them for redaction: "
        + ", ".join(offenders)
    )


@pytest.mark.parametrize("version_dir", _VERSIONS, ids=_key)
def test_every_integration_field_declares_its_hosts(version_dir: Path) -> None:
    for field in _integration_fields(version_dir):
        hosts = field.get("hosts")
        assert isinstance(hosts, list) and hosts, (
            f"{_key(version_dir)} field {field.get('name')!r} declares no 'hosts'"
        )
        for host in hosts:
            assert isinstance(host, str) and host == host.strip().lower(), (_key(version_dir), host)
            assert "*" not in host and "/" not in host and ":" not in host, (
                f"{_key(version_dir)}: hosts are exact names, not patterns or URLs: {host!r}"
            )


@pytest.mark.parametrize("version_dir", _VERSIONS, ids=_key)
def test_an_integration_field_cannot_take_a_variable(version_dir: Path) -> None:
    # The deploy step must name the exact secret to grant; a {{vars.*}} value is only
    # known at run time, so it is refused (INTEGRATION_REFERENCE_INVALID).
    for field in _integration_fields(version_dir):
        assert field.get("supports_variables") is not True, (
            f"{_key(version_dir)} field {field.get('name')!r} must not support variables"
        )


def test_every_exemption_still_exists() -> None:
    present = {_key(v) for v in _version_dirs()}
    assert set(_EXEMPT) <= present, set(_EXEMPT) - present
