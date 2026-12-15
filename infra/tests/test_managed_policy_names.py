"""Guardrail: a fixed-name IAM ManagedPolicy must never be replaced under its own name.

CloudFormation cannot update a ManagedPolicy description in place. It creates the replacement
first, so a fixed ``ManagedPolicyName`` makes the update fail with "A policy called X already
exists". The rule (see ``constructs/core/policy_names.py``): no fixed name, or a name built by
``replacement_safe_policy_name``. The few policies below keep an exact name because runtime
code computes it; their description is pinned, so editing it fails this test and forces a
rename (or a move to ``replacement_safe_policy_name``) in the same change.
"""

import ast
import hashlib
from pathlib import Path

import pytest

from constructs.core.policy_names import replacement_safe_policy_name

INFRA = Path(__file__).resolve().parent.parent

#: (file, construct id) -> digest of the description source. Update only together with a
#: rename of the physical name; an edit alone breaks every existing deployment's update.
PINNED_FIXED_NAMES = {
    ("constructs/domain/satellite_support.py", "SatelliteRuntimeRoleBoundary"): "95ac507db56f",
    ("stacks/connector_service_stack.py", "ConnectorRoleBoundary"): "93fd52d2e960",
    # No description at all: adding one replaces the policy.
    ("stacks/pipelines_service_stack.py", "PipelineRuntimePermsBoundary"): "e3b0c44298fc",
}


def _fixed_name_policies() -> list[tuple[str, str, str, str]]:
    found = []
    for path in sorted(INFRA.rglob("*.py")):
        rel = path.relative_to(INFRA).as_posix()
        if rel.startswith(("tests/", ".venv/", "cdk.out/")):
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "iam.ManagedPolicy"):
                continue
            kwargs = {k.arg: k.value for k in node.keywords}
            if "managed_policy_name" not in kwargs:
                continue
            construct_id = node.args[1].value if len(node.args) > 1 else "?"
            description = ast.unparse(kwargs["description"]) if "description" in kwargs else ""
            digest = hashlib.sha256(description.encode()).hexdigest()[:12]
            found.append((rel, construct_id, ast.unparse(kwargs["managed_policy_name"]), digest))
    return found


def test_every_fixed_name_managed_policy_is_replacement_safe_or_pinned():
    for rel, construct_id, name_expr, digest in _fixed_name_policies():
        if "replacement_safe_policy_name" in name_expr:
            continue
        assert PINNED_FIXED_NAMES.get((rel, construct_id)) == digest, (
            f"{rel}: ManagedPolicy {construct_id} has a fixed name and an unpinned or edited "
            "description. Drop the name, or use replacement_safe_policy_name "
            "(constructs/core/policy_names.py)."
        )


def test_the_pins_still_point_at_a_policy():
    present = {(rel, cid) for rel, cid, _, _ in _fixed_name_policies()}
    assert set(PINNED_FIXED_NAMES) <= present, "a pinned fixed-name policy was removed or renamed"


def test_the_replacement_safe_name_follows_the_description():
    a = replacement_safe_policy_name("p-e-modelctl-runtime-boundary", "one")
    assert a == replacement_safe_policy_name("p-e-modelctl-runtime-boundary", "one")
    assert a != replacement_safe_policy_name("p-e-modelctl-runtime-boundary", "two")
    assert a.startswith("p-e-modelctl-runtime-boundary-")


def test_an_overlong_name_is_refused():
    with pytest.raises(ValueError):
        replacement_safe_policy_name("x" * 130, "d")
