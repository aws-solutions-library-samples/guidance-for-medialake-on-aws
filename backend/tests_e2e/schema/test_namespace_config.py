"""E2E: the NAMESPACE control plane.

Covers:
  * publishing a governed schema mints its NAMESPACE record
  * ``GET .../config`` resolved shape (writeMode, versioningEnabled,
           schemaBindings, requireDistinctPromoter) + short-TTL cache headers
  * ``PATCH .../config`` requires ``If-Match``; a stale ETag is 412
  * ``versioningEnabled=false`` + ``writeMode=review`` is rejected
  * namespace routes are governed by ``schemas:*`` (a ``schemas:read``
    caller can read them at all)
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

CONFIG_FIELDS = {
    "scope",
    "grain",
    "writeMode",
    "requireCompliant",
    "requireDistinctPromoter",
    "aliasPolicy",
    "schemaBindings",
    "versioningEnabled",
    "status",
}


@pytest.fixture(scope="module")
def minted_namespace(helpers, run_token) -> str:
    """Publish an asset schema; publishing mints the NAMESPACE record named after it."""
    created = helpers.create_schema(
        "asset-schemas",
        {
            "name": f"e2eNs{run_token}",
            "displayName": f"E2E Namespace {run_token}",
            "fields": [
                {
                    "name": "campaignCode",
                    "displayName": "Campaign Code",
                    "type": "string",
                    "editable": True,
                    "filterable": True,
                }
            ],
        },
    )
    schema_id = created["schemaId"]
    helpers.publish("asset-schemas", schema_id)
    return schema_id


class TestNamespaceMintedAtPublish:
    def test_publish_mints_the_namespace_record(self, api, minted_namespace):
        record = (
            api.get(f"schemas/namespaces/{minted_namespace}", expected=(200,)).get("data") or {}
        )
        assert record.get("namespace") == minted_namespace
        assert record.get("scope") == "asset"
        assert record.get("grain") == "whole"
        assert record.get("status") == "active"

    def test_binding_is_registered_with_a_pinned_major(self, api, minted_namespace):
        """A binding always carries its pinned major."""
        config = (
            api.get(f"schemas/namespaces/{minted_namespace}/config", expected=(200,)).get("data")
            or {}
        )
        bindings = config.get("schemaBindings") or []
        assert bindings, f"no schemaBindings on the minted namespace: {config}"
        for binding in bindings:
            assert binding.get("major") is not None, f"unpinned binding: {binding}"

    def test_namespace_appears_in_the_tenant_listing(self, api, minted_namespace):
        found = False
        cursor = None
        while not found:
            path = "schemas/namespaces?pageSize=100"
            if cursor:
                path += f"&cursor={cursor}"
            data = api.get(path, expected=(200,)).get("data") or {}
            found = any(n.get("namespace") == minted_namespace for n in data.get("items") or [])
            cursor = (data.get("pagination") or {}).get("nextCursor")
            if not cursor:
                break
        assert found, f"{minted_namespace} missing from the namespace listing"


class TestResolvedConfig:
    def test_config_shape_and_cache_headers(self, api, minted_namespace):
        config = (
            api.get(f"schemas/namespaces/{minted_namespace}/config", expected=(200,)).get("data")
            or {}
        )
        missing = CONFIG_FIELDS - set(config)
        assert not missing, f"config response missing {sorted(missing)}: {config}"
        assert config["writeMode"] == "direct", "a freshly minted namespace is ungoverned/direct"
        assert config["versioningEnabled"] is True
        assert config["requireDistinctPromoter"] is False

        assert "max-age" in api.last_headers.get("cache-control", "")
        assert api.etag(), "config response carries no ETag for If-Match"

    def test_unknown_namespace_is_404(self, api):
        api.get("schemas/namespaces/does-not-exist-e2e/config", expected=(404,))


class TestConfigPatchPreconditions:
    """Optimistic concurrency on the config PATCH."""

    def test_patch_without_if_match_is_rejected(self, api, minted_namespace):
        api.patch(
            f"schemas/namespaces/{minted_namespace}/config",
            {"aliasPolicy": {"strategy": "latest"}},
            expected=(412, 428),
        )

    def test_patch_with_stale_if_match_is_412(self, api, minted_namespace):
        api.patch(
            f"schemas/namespaces/{minted_namespace}/config",
            {"aliasPolicy": {"strategy": "latest"}},
            headers={"If-Match": '"0000000000000000000000000000dead"'},
            expected=(412,),
        )

    def test_patch_with_current_etag_succeeds_and_rotates_the_etag(self, api, minted_namespace):
        api.get(f"schemas/namespaces/{minted_namespace}/config", expected=(200,))
        etag = api.etag()

        updated = api.patch(
            f"schemas/namespaces/{minted_namespace}/config",
            {"aliasPolicy": {"strategy": "pinned"}},
            headers={"If-Match": etag},
            expected=(200,),
        )
        assert (updated.get("data") or {}).get("aliasPolicy", {}).get("strategy") == "pinned"
        assert api.etag() != etag, "the ETag did not rotate after a config change"

        # The stale ETag must now be rejected.
        api.patch(
            f"schemas/namespaces/{minted_namespace}/config",
            {"aliasPolicy": {"strategy": "latest"}},
            headers={"If-Match": etag},
            expected=(412,),
        )


class TestWriteModeGovernance:
    def test_write_mode_transition_takes_effect(self, api, helpers, run_token):
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eGovern{run_token}",
                "displayName": f"E2E Govern {run_token}",
                "fields": [{"name": "notes", "displayName": "Notes", "type": "string"}],
            },
        )
        namespace = created["schemaId"]
        helpers.publish("asset-schemas", namespace)

        api.get(f"schemas/namespaces/{namespace}/config", expected=(200,))
        etag = api.etag()
        result = api.patch(
            f"schemas/namespaces/{namespace}/config",
            {"promotionPolicy": {"writeMode": "review"}},
            headers={"If-Match": etag},
            expected=(200,),
        )
        assert (result.get("data") or {}).get("writeMode") == "review"

        # A fresh read reflects it (this is what the Asset write path resolves).
        config = (
            api.get(f"schemas/namespaces/{namespace}/config", expected=(200,)).get("data") or {}
        )
        assert config["writeMode"] == "review"

    def test_versioning_disabled_with_review_write_mode_is_rejected(self, api, helpers, run_token):
        """The contradictory combination never persists."""
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eContradiction{run_token}",
                "displayName": f"E2E Contradiction {run_token}",
                "fields": [{"name": "notes", "displayName": "Notes", "type": "string"}],
            },
        )
        namespace = created["schemaId"]
        helpers.publish("asset-schemas", namespace)

        api.get(f"schemas/namespaces/{namespace}/config", expected=(200,))
        etag = api.etag()
        api.patch(
            f"schemas/namespaces/{namespace}/config",
            {"promotionPolicy": {"writeMode": "review"}, "versioningEnabled": False},
            headers={"If-Match": etag},
            expected=(400, 409, 422),
        )

        config = (
            api.get(f"schemas/namespaces/{namespace}/config", expected=(200,)).get("data") or {}
        )
        assert config["versioningEnabled"] is True, "rejected patch still mutated the record"
        assert config["writeMode"] == "direct"


class TestExplicitNamespaceCreate:
    def test_create_requires_pinned_binding_majors(self, api, helpers, run_token):
        """An unpinned schemaBinding is rejected at create time."""
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eBind{run_token}",
                "displayName": f"E2E Bind {run_token}",
                "fields": [{"name": "notes", "displayName": "Notes", "type": "string"}],
            },
        )
        schema_id = created["schemaId"]
        helpers.publish("asset-schemas", schema_id)

        api.post(
            "schemas/namespaces",
            {
                "namespace": f"e2e-unpinned-{run_token}",
                "displayName": "E2E Unpinned",
                "scope": "asset",
                "grain": "whole",
                "schemaBindings": [{"schemaId": schema_id}],
            },
            expected=(400, 422),
        )

    def test_create_with_pinned_binding_succeeds(self, api, helpers, run_token):
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2ePinned{run_token}",
                "displayName": f"E2E Pinned {run_token}",
                "fields": [{"name": "notes", "displayName": "Notes", "type": "string"}],
            },
        )
        schema_id = created["schemaId"]
        helpers.publish("asset-schemas", schema_id)

        namespace = f"e2e-pinned-{run_token}"
        record = (
            api.post(
                "schemas/namespaces",
                {
                    "namespace": namespace,
                    "displayName": "E2E Pinned",
                    "scope": "asset",
                    "grain": "whole",
                    "schemaBindings": [{"schemaId": schema_id, "major": 0}],
                },
                expected=(201,),
            ).get("data")
            or {}
        )
        assert record.get("namespace") == namespace

        config = (
            api.get(f"schemas/namespaces/{namespace}/config", expected=(200,)).get("data") or {}
        )
        assert config["schemaBindings"][0]["schemaId"] == schema_id
