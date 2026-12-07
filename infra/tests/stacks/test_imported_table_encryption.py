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

import json
import pathlib
import re

_STACKS = pathlib.Path(__file__).resolve().parents[2] / "stacks"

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


class TestAuthorizerCanResolveCollections:
    """The authorizer must be able to point-read a collection's core row.

    ``resource_attributes`` declares ``COLLECTIONS_TABLE_NAME`` for the
    ``collections`` / ``collection`` scopes. If the authorizer's environment lacks
    it, the resolver cannot fetch the owner / owning-team / sharing attributes and
    fails CLOSED: every collection-scoped request is denied with
    ``resource attribute unresolved (resource-table-unconfigured)``.

    That is what happened on the first working deploy to a dev account — creation
    succeeded (no resource id to resolve) while every read, share, favourite and
    delete returned 403.
    """

    def test_api_stack_sets_the_collections_table_env_var(self):
        text = (_STACKS / "api_stack.py").read_text(encoding="utf-8")
        assert '"COLLECTIONS_TABLE_NAME"' in text, (
            "the authorizer environment must carry COLLECTIONS_TABLE_NAME or every "
            "collection-scoped authorization fails closed"
        )

    def test_api_stack_grants_getitem_on_the_collections_table(self):
        text = (_STACKS / "api_stack.py").read_text(encoding="utf-8")
        assert "collections_table_name" in text
        # The grant must reference the collections table in the scoped statement.
        block = text.split('actions=["dynamodb:GetItem"]', 1)
        assert len(block) > 1, "no scoped GetItem statement found"
        assert "collections_table_name" in block[1][:600], (
            "the collections table is not in the authorizer's scoped GetItem grant"
        )

    def test_the_env_var_name_matches_what_the_resolver_reads(self):
        resolver = (
            _STACKS.parents[1]
            / "backend"
            / "src"
            / "auth"
            / "custom_authorizer"
            / "resource_attributes.py"
        )
        if not resolver.exists():
            import pytest

            pytest.skip("authorizer source not available")
        assert 'table_env_var="COLLECTIONS_TABLE_NAME"' in resolver.read_text(encoding="utf-8")
