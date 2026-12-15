"""Imported tables must carry their encryption key.

The collections table is created in ``DataPlaneStack`` with the core
customer-managed KMS key. DynamoDB decrypts using the **caller's** credentials, so
any principal granted read/write on the table also needs ``kms:Decrypt`` (and
``kms:GenerateDataKey`` for writes) on that key.

CDK adds those statements automatically — but only if it knows the key. An
imported table (``from_table_arn`` / ``from_table_attributes`` without
``encryption_key``) has none, so ``grant_read_write_data`` silently produces a
DynamoDB-only policy. The infrastructure looks correct and every write fails at
runtime:

    KMS key access denied ... <prefix>-<env>-collections-api is not authorized to
    perform: kms:Decrypt

That is exactly what happened on the first deploy to a dev account: the health
route returned 200 while ``POST /collections`` returned 403. These tests pin the
fix so the grant cannot silently regress to DynamoDB-only.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re

_STACKS = pathlib.Path(__file__).resolve().parents[2] / "stacks"


def _authorizer_grants_naming(marker: str) -> list[tuple[list[str], list[str]]]:
    """``(actions, resource_arns)`` of each ``iam.Grant.add_to_principal`` on the authorizer
    whose resource list mentions *marker* (read from ``api_stack.py``'s source)."""
    tree = ast.parse((_STACKS / "api_stack.py").read_text(encoding="utf-8"))
    found: list[tuple[list[str], list[str]]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_to_principal"
        ):
            continue
        kw = {k.arg: k.value for k in node.keywords}
        if "actions" not in kw or "resource_arns" not in kw:
            continue
        resources = [ast.unparse(e) for e in getattr(kw["resource_arns"], "elts", [])]
        if any(marker in r for r in resources):
            actions = [e.value for e in kw["actions"].elts]
            found.append((actions, resources))
    return found


#: Stacks that import the collections table and grant a Lambda access to it.
_IMPORTERS = ("collections_service_stack.py", "notifications_stack.py")


class TestImportedCollectionsTableCarriesItsKey:
    def test_importers_pass_an_encryption_key(self):
        missing = []
        for name in _IMPORTERS:
            text = (_STACKS / name).read_text(encoding="utf-8")
            if "CollectionsTable" not in text:
                continue
            if "encryption_key=" not in text:
                missing.append(name)
        assert missing == [], (
            "these stacks import the collections table without its encryption key, "
            f"so their grants omit kms:Decrypt and fail at runtime: {missing}"
        )

    def test_importers_do_not_use_from_table_arn_alone(self):
        """``from_table_arn`` cannot take a key, so it cannot be correct here."""
        offenders = []
        for name in _IMPORTERS:
            text = (_STACKS / name).read_text(encoding="utf-8")
            for m in re.finditer(
                r"from_table_arn\(\s*self,\s*\"([^\"]*[Cc]ollections[^\"]*)\"", text
            ):
                offenders.append(f"{name}:{m.group(1)}")
        assert offenders == [], (
            f"use from_table_attributes(..., encryption_key=...) so grants include KMS: {offenders}"
        )

    def test_key_comes_from_the_shared_core_parameter(self):
        for name in _IMPORTERS:
            text = (_STACKS / name).read_text(encoding="utf-8")
            if "encryption_key=" not in text:
                continue
            assert "core_kms_key_arn" in text, (
                f"{name} should resolve the key from the shared core SSM parameter"
            )


class TestSynthesizedPolicyGrantsKms:
    """Assert on the template, not just the source."""

    def test_collections_lambdas_get_kms_statements(self):
        template_path = (
            pathlib.Path(__file__).resolve().parents[3]
            / "cdk.out"
            / "m2-dev-CollectionsServiceStack.template.json"
        )
        if not template_path.exists():
            import pytest

            pytest.skip("no synthesized template available (run cdk synth first)")
        doc = json.loads(template_path.read_text())
        kms_actions = set()
        for res in doc["Resources"].values():
            if res["Type"] != "AWS::IAM::Policy":
                continue
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action") or []
                if isinstance(actions, str):
                    actions = [actions]
                kms_actions.update(a for a in actions if str(a).startswith("kms:"))
        assert kms_actions, (
            "no kms:* action appears in any CollectionsServiceStack policy — "
            "grants on the encrypted table would fail at runtime"
        )
        assert any("Decrypt" in a for a in kms_actions), f"kms:Decrypt missing: {kms_actions}"


class TestAuthorizerReadsCollectionAccessFromTheProjection:
    """The authorizer decides a collection from Auth's projection; the Collections table is a fallback.

    The authorizer environment must carry the projection table's name: without it every
    collection-scoped request is denied with ``resource attribute unresolved
    (resource-table-unconfigured)``. The decision record
    (collection-access-through-auth-projection) lets it read the Collections table directly
    only for a collection whose projection row has not arrived yet, with one ``GetItem``.
    Its grant on that table is ``dynamodb:GetItem`` on the table ARN alone: no Query, Scan,
    write or index.
    """

    def test_api_stack_sets_the_projection_table_env_var(self):
        text = (_STACKS / "api_stack.py").read_text(encoding="utf-8")
        assert '"AUTHZ_PROJECTION_TABLE_NAME"' in text, (
            "the authorizer environment must carry AUTHZ_PROJECTION_TABLE_NAME or every "
            "collection-scoped authorization fails closed"
        )

    def test_the_authorizer_reads_the_collections_table_with_get_item_only(self):
        grants = _authorizer_grants_naming("collections_table_name")
        assert len(grants) == 1, "exactly one grant may name the Collections table"
        actions, resources = grants[0]
        assert actions == ["dynamodb:GetItem"]
        assert len(resources) == 1
        assert resources[0].endswith("table/{collections_table_name}'"), (
            "the table ARN alone: an index ARN (or a wildcard) would let the authorizer query it"
        )

    def test_the_projection_stays_the_authorizers_normal_source(self):
        grants = _authorizer_grants_naming("_authz_projection_table")
        assert len(grants) == 1
        actions, _resources = grants[0]
        assert sorted(actions) == ["dynamodb:BatchGetItem", "dynamodb:GetItem"]
        text = (_STACKS / "api_stack.py").read_text(encoding="utf-8")
        assert '"AUTHZ_PROJECTION_TABLE_NAME": self._authz_projection_table.table_name' in text

    def test_the_env_var_name_matches_what_the_authorizer_reads(self):
        authorizer = (
            _STACKS.parents[1]
            / "backend"
            / "src"
            / "auth"
            / "custom_authorizer"
            / "collection_authz.py"
        )
        if not authorizer.exists():
            import pytest

            pytest.skip("authorizer source not available")
        assert 'TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"' in authorizer.read_text(encoding="utf-8")
