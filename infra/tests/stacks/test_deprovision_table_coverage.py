"""The deprovision sweep list names exactly the service tables the app deploys.

The sweeper reads ``SERVICE_TABLE_NAMES`` and skips a table that does not exist.
A name that points at no deployed table therefore hides every runtime resource
recorded in the table it should have named, and teardown leaves them behind. And
a swept table encrypted with a customer-managed key cannot be read at all unless
the sweeper role can use that key through DynamoDB.

This synthesizes the real app (a subprocess, like ``test_iam_role_ceiling``,
because ``app.py`` changes cwd and synthesizes at import) and checks the sweeper's
table list against every DynamoDB table in the assembly.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests._app_synth import inherited_env


@pytest.fixture(scope="module")
def assembly(tmp_path_factory) -> dict[str, dict]:
    """Template file name → Resources, for every stack and nested stack."""
    infra_root = Path(__file__).resolve().parents[2]
    outdir = tmp_path_factory.mktemp("deprovision_tables") / "assembly"
    # inherited_env(): a leaked CDK_DEFAULT_ACCOUNT makes app.py skip every
    # environment and exit 0 with no stacks (see tests/_app_synth.py).
    env = {**inherited_env(), "CDK_OUTDIR": str(outdir), "JSII_DEPRECATED": "quiet"}
    env.setdefault("MEDIALAKE_SYNTH_ACCOUNT", "111122223333")
    result = subprocess.run(
        [sys.executable, str(infra_root / "app.py")],
        cwd=infra_root,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"synth failed:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
    )
    templates = {
        path.name: json.loads(path.read_text()).get("Resources", {})
        for path in outdir.rglob("*.template.json")
    }
    assert templates, "synth produced no templates"
    return templates


def _deployed_tables(assembly: dict[str, dict]) -> dict[str, dict]:
    """Physical table name → table properties, for every literal TableName."""
    tables: dict[str, dict] = {}
    for resources in assembly.values():
        for resource in resources.values():
            if resource["Type"] not in ("AWS::DynamoDB::Table", "AWS::DynamoDB::GlobalTable"):
                continue
            name = resource.get("Properties", {}).get("TableName")
            if isinstance(name, str):
                assert name not in tables, f"table {name} is defined twice"
                tables[name] = resource["Properties"]
    return tables


def _sweeper(assembly: dict[str, dict]) -> tuple[list[str], list[dict]]:
    """The sweeper's SERVICE_TABLE_NAMES and its role's policy statements."""
    for name, resources in assembly.items():
        if "DeprovisionStack" not in name:
            continue
        for resource in resources.values():
            env = resource.get("Properties", {}).get("Environment", {}).get("Variables", {})
            if resource["Type"] == "AWS::Lambda::Function" and "SERVICE_TABLE_NAMES" in env:
                statements = [
                    stmt
                    for r in resources.values()
                    if r["Type"] == "AWS::IAM::Policy"
                    for stmt in r["Properties"]["PolicyDocument"]["Statement"]
                ]
                return env["SERVICE_TABLE_NAMES"].split(","), statements
    raise AssertionError("no DeprovisionStack sweeper with SERVICE_TABLE_NAMES in the assembly")


def test_every_swept_table_is_deployed_once(assembly):
    swept, _ = _sweeper(assembly)
    deployed = _deployed_tables(assembly)
    assert len(swept) == len(set(swept)), f"duplicate names in the sweep list: {swept}"
    missing = sorted(set(swept) - set(deployed))
    assert not missing, f"the sweep list names tables the app does not deploy: {missing}"


def test_the_entities_control_table_is_swept_and_no_old_entities_table(assembly):
    swept, _ = _sweeper(assembly)
    assert any(name.endswith("-entities-control") for name in swept)
    # The pre-split "-entities" table holds no registry rows and is not deployed.
    assert not any(name.endswith("-entities") for name in swept)


def _uses_a_customer_managed_key(props: dict) -> bool:
    """A Table names its key in SSESpecification; a GlobalTable per replica."""
    if (props.get("SSESpecification") or {}).get("KMSMasterKeyId"):
        return True
    return any(
        (replica.get("SSESpecification") or {}).get("KMSMasterKeyId")
        for replica in props.get("Replicas", [])
    )


def test_cmk_encrypted_swept_tables_are_covered_by_the_kms_grant(assembly):
    swept, statements = _sweeper(assembly)
    deployed = _deployed_tables(assembly)
    cmk_tables = sorted(
        name for name in swept if _uses_a_customer_managed_key(deployed.get(name, {}))
    )
    # The collections, reviews and models-runtime tables use the core CMK today. When another swept
    # table moves to a customer-managed key, extend UseCoreKeyThroughDynamoDb in
    # constructs/domain/deprovision.py to cover that key, then update this list.
    # Names without the ``{prefix}-{env}-`` lead, since a table name may itself hold a dash.
    assert sorted(name.split("-", 2)[-1] for name in cmk_tables) == [
        "collections-v2",
        "models-runtime",
        "reviews",
    ]
    kms = [s for s in statements if s.get("Sid") == "UseCoreKeyThroughDynamoDb"]
    assert len(kms) == 1
    assert "kms:Decrypt" in kms[0]["Action"]
    assert "kms:ViaService" in json.dumps(kms[0]["Condition"])
