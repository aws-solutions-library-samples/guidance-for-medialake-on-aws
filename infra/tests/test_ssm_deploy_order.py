"""Every deploy-time SSM read resolves to a parameter an upstream stack writes.

This is the invariant behind the most opaque deploy failure the platform has::

    Unable to fetch parameters [/ml2/dev/observability/escalator-function-arn]
    from parameter store for this account.

``ssm.StringParameter.value_for_string_parameter`` does not synthesize a resource.
It compiles to an ``AWS::SSM::Parameter::Value<String>`` **template parameter**,
which CloudFormation resolves while it builds the changeset — before the first
resource event. So when the producer has not deployed yet the consumer stack aborts
whole, with no failed resource to point at and nothing in its event stream. That is
why the failure reads like a broken account rather than a missing edge, and why it
only ever shows up on a *clean* account: once the parameter exists, every later
deploy resolves it regardless of ordering, and the bug goes back into hiding.

Nine stacks had drifted this way at once, because the reads are not written by hand
in the consuming stack. ``LambdaFactory`` reads the alarm topic ARN for any function
it alarms, and ``ManagedQueue`` reads the DLQ escalator ARN for any queue it
watches — so a stack acquires the dependency just by adding a Lambda or a queue,
with no line in ``app.py`` to remind anyone that it now needs one.

The check therefore works off the synthesized templates rather than the source:

1. **Readers** — every ``AWS::SSM::Parameter::Value<*>`` template parameter, plus
   every ``{{resolve:ssm:...}}`` dynamic reference, mapped to the stack using it.
2. **Writers** — every ``AWS::SSM::Parameter`` resource, mapped to its stack.
3. **Assert** — for each reader, some writer of that path is in the reader's
   transitive ``add_dependency`` closure (or is the reader itself).

Paths with no in-app writer are exempt via :data:`EXTERNALLY_WRITTEN`; a read whose
producer is a runtime process rather than CloudFormation cannot be ordered by a
stack edge, so it needs its own rationale instead.

"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests._app_synth import inherited_env

#: Parameters written by something other than a CloudFormation resource in this app,
#: matched as regexes so the resource prefix and environment stay free. Each entry
#: needs a reason why a stack dependency cannot express the ordering, because the
#: alternative — adding a pattern here to silence a real missing edge — is exactly the
#: bug this test exists to catch.
EXTERNALLY_WRITTEN: dict[str, str] = {
    # Written by `cdk bootstrap`, long before any app stack deploys.
    r"^/cdk-bootstrap/[^/]+/version$": "CDK bootstrap stack, not part of this app",
    # Written by the connector-layer CodeBuild project (buildspecs/build-native-layer.yml
    # does `aws ssm put-parameter`), so no CloudFormation resource declares it. Ordering
    # is still enforced: ConnectorServiceStack depends on ConnectorBuildStack, whose
    # trigger custom resource blocks until the build finishes.
    r"^/[^/]+/[^/]+/connectors/connector-layer/arn$": (
        "written by the connector-layer CodeBuild build; ordered via "
        "ConnectorServiceStack -> ConnectorBuildStack and its blocking build trigger"
    ),
}


def _is_externally_written(path: str) -> bool:
    return any(re.match(pattern, path) for pattern in EXTERNALLY_WRITTEN)


_DYNAMIC_SSM_REF = re.compile(r"\{\{resolve:ssm(?:-secure)?:([^:}]+?)(?::\d+)?\}\}")


def _synthesize_app(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    """Synthesize the real app once and return its cloud assembly manifest.

    Runs ``app.py`` in a **subprocess** rather than importing it. The real app is
    the right target — the ordering being asserted lives in its ``add_dependency``
    calls, so a reconstructed stack set would only test the reconstruction — but
    importing it in-process is not safe here: ``app.py`` calls ``normalize_cwd()``
    at module scope and ``app.synth()`` at the bottom. Under ``pytest -n auto`` the
    chdir leaks into every other test sharing that xdist worker, which broke ~10
    unrelated tests (asset paths resolving to ``infra/infra/...``) purely by
    collection order. A subprocess keeps the cwd change where it belongs.
    """
    infra_root = Path(__file__).resolve().parent.parent
    outdir = tmp_path / "assembly"
    result = subprocess.run(
        [sys.executable, str(infra_root / "app.py")],
        cwd=infra_root,
        # A naming-only placeholder account, as in test_iam_role_ceiling.py and the
        # verify:synth CI job: without it every account-qualified bucket name refuses
        # to synthesize and this test cannot run at all.
        env={
            "MEDIALAKE_SYNTH_ACCOUNT": "111122223333",
            **inherited_env(),
            "CDK_OUTDIR": str(outdir),
            "JSII_DEPRECATED": "quiet",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"synthesizing app.py failed (exit {result.returncode}):\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
    )
    manifest = outdir / "manifest.json"
    assert manifest.exists(), f"no cloud assembly at {outdir}:\n{result.stdout[-2000:]}"
    return json.loads(manifest.read_text()), outdir


@pytest.fixture(scope="module")
def assembly(tmp_path_factory) -> tuple[dict[str, Any], Path]:
    return _synthesize_app(tmp_path_factory.mktemp("ssm_deploy_order"))


@pytest.fixture(scope="module")
def stacks(assembly) -> dict[str, dict[str, Any]]:
    manifest, _ = assembly
    return {
        name: artifact
        for name, artifact in manifest["artifacts"].items()
        if artifact["type"] == "aws:cloudformation:stack"
    }


def _dependency_closure(stacks: dict[str, dict[str, Any]], name: str) -> set[str]:
    """Every stack transitively upstream of ``name`` (excluding itself)."""
    closure: set[str] = set()
    frontier = [name]
    while frontier:
        current = frontier.pop()
        for dep in stacks.get(current, {}).get("dependencies", []):
            if dep in stacks and dep not in closure:
                closure.add(dep)
                frontier.append(dep)
    return closure


def _collect(stacks, assembly_dir) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Map SSM path -> reading stacks, and SSM path -> writing stacks."""
    readers: dict[str, set[str]] = {}
    writers: dict[str, set[str]] = {}

    for name, artifact in stacks.items():
        raw = (assembly_dir / artifact["properties"]["templateFile"]).read_text()
        template = json.loads(raw)

        # Deploy-time reads compiled to template parameters.
        for definition in (template.get("Parameters") or {}).values():
            if str(definition.get("Type", "")).startswith("AWS::SSM::Parameter::Value"):
                default = definition.get("Default")
                if isinstance(default, str):
                    readers.setdefault(default, set()).add(name)

        # Deploy-time reads expressed as dynamic references.
        for path in _DYNAMIC_SSM_REF.findall(raw):
            readers.setdefault(path, set()).add(name)

        for resource in (template.get("Resources") or {}).values():
            if resource.get("Type") == "AWS::SSM::Parameter":
                declared = resource.get("Properties", {}).get("Name")
                if isinstance(declared, str):
                    writers.setdefault(declared, set()).add(name)

    return readers, writers


def test_every_deploy_time_ssm_read_has_an_upstream_writer(stacks, assembly):
    """No stack resolves an SSM parameter its dependency closure does not produce."""
    _, assembly_dir = assembly
    readers, writers = _collect(stacks, assembly_dir)

    violations: list[str] = []
    for path, reading_stacks in sorted(readers.items()):
        if _is_externally_written(path):
            continue
        producing = writers.get(path)
        if not producing:
            violations.append(
                f"{path}\n"
                f"      read by: {', '.join(sorted(reading_stacks))}\n"
                f"      but NO stack in the app writes it. Either publish it, or add it to "
                f"EXTERNALLY_WRITTEN with the reason a stack edge cannot order it."
            )
            continue
        for reader in sorted(reading_stacks):
            if reader in producing:
                continue
            upstream = _dependency_closure(stacks, reader)
            if not (producing & upstream):
                violations.append(
                    f"{path}\n"
                    f"      read at deploy time by: {reader}\n"
                    f"      written by: {', '.join(sorted(producing))}\n"
                    f"      which is NOT upstream of the reader. Add "
                    f"`{reader}.add_dependency(<producer>)` in app.py."
                )

    assert not violations, (
        "Deploy-time SSM reads that a clean-account deploy cannot resolve "
        "(CloudFormation fails these while building the changeset, with "
        '"Unable to fetch parameters [...] from parameter store" and no failed '
        "resource):\n\n  " + "\n\n  ".join(violations)
    )


def test_observability_producers_are_upstream_of_every_consumer(stacks, assembly):
    """The two shared-construct parameters specifically — the drift that broke a deploy.

    Guards the blanket edges in ``app.py``: ``LambdaFactory`` and ``ManagedQueue``
    inject these reads, so a new stack picks up the dependency without touching
    ``app.py``. Asserted separately from the general check so a regression names the
    actual mechanism rather than just one path.
    """
    _, assembly_dir = assembly
    readers, writers = _collect(stacks, assembly_dir)

    shared = [
        path
        for path in readers
        if path.endswith(
            ("/observability/alarm-topic-arn", "/observability/escalator-function-arn")
        )
    ]
    assert shared, "expected the alarm-topic and escalator parameters to be read somewhere"

    for path in sorted(shared):
        producing = writers[path]
        for reader in sorted(readers[path]):
            if reader in producing:
                continue
            upstream = _dependency_closure(stacks, reader)
            assert producing & upstream, (
                f"{reader} reads {path} at deploy time but does not depend on "
                f"{' or '.join(sorted(producing))}. A stack that creates a Lambda or a "
                f"ManagedQueue acquires this read implicitly — the blanket dependency in "
                f"app.py is what keeps it ordered."
            )


def _stack_named(stacks: dict[str, dict[str, Any]], suffix: str) -> str:
    matches = [name for name in stacks if name.endswith(f"-{suffix}")]
    assert len(matches) == 1, f"expected one stack ending in -{suffix}, found {matches}"
    return matches[0]


def test_the_node_catalog_deploys_after_the_deploy_worker(stacks):
    """Not an SSM read, but a deploy-order invariant read off the same assembly.

    NodesServiceStack's seeder publishes node versions; a published patch is adopted
    into deployed pipelines and redeployed straight away, and every redeploy resolves
    node definitions — compute tier included — from that catalog through the deploy
    worker in PipelinesServiceStack. Seeding before the worker is current lets an
    older worker deploy against the new rows: one that read the tier off the newest
    version started a pinned Lambda image as a Fargate task, which never runs.
    """
    nodes = _stack_named(stacks, "NodesServiceStack")
    pipelines = _stack_named(stacks, "PipelinesServiceStack")
    assert pipelines in _dependency_closure(stacks, nodes), (
        f"{nodes} must depend on {pipelines}: "
        "`nodes_service_stack.add_dependency(pipelines_service_stack)` in app.py"
    )


def test_the_service_identity_migration_deploys_after_every_other_stack(stacks):
    """The migration ends by switching the authorizer to enforcing, one-way. Any stack
    that deploys after it ships its proof-sending callers too late: they are refused
    until (and unless) that stack's own deploy succeeds. Only the deprovision stack —
    which must be torn down first — may come after it."""
    migration = _stack_named(stacks, "ServiceIdentityMigrationStack")
    deprovision = _stack_named(stacks, "DeprovisionStack")
    upstream = _dependency_closure(stacks, migration)
    missing = sorted(set(stacks) - upstream - {migration, deprovision})
    assert not missing, f"{migration} does not depend on: {missing}"
    assert migration in _dependency_closure(stacks, deprovision)


def test_the_connector_settings_migration_runs_after_the_connectors_and_before_enforcing(stacks):
    """The settings migration upgrades S3 Workers onto the version catalog's current version and
    reads the managed-intake record the connectors seed writes, so it follows every
    other stack; the identity migration switches to enforcing only once the Workers
    send the proof, so it follows the settings migration."""
    settings = _stack_named(stacks, "ConnectorSettingsMigrationStack")
    identity = _stack_named(stacks, "ServiceIdentityMigrationStack")
    deprovision = _stack_named(stacks, "DeprovisionStack")
    upstream = _dependency_closure(stacks, settings)
    missing = sorted(set(stacks) - upstream - {settings, identity, deprovision})
    assert not missing, f"{settings} does not depend on: {missing}"
    assert settings in _dependency_closure(stacks, identity)
