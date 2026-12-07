"""Tests for internal authoring + SemVer versioning routes (Tasks 11, 12).

 (create/edit/delete, name-uniqueness, scope,
tenant isolation) and 6.1-6.4 (freeze version, immutability TEMPLATE-019,
is_breaking, newest-first history, TEMPLATE-002 on missing version).
"""

from __future__ import annotations

import deps

AUTHOR = "templates:create,templates:update,templates:delete,templates:read"


def _create(
    invoke,
    claims,
    *,
    name="Ingest Pipeline",
    domain="pipeline",
    scope="tenant",
    permissions=AUTHOR,
    **kw,
):
    return invoke(
        "POST",
        "/templates",
        claims=claims(permissions=permissions, **kw),
        body={"name": name, "domain": domain, "scope": scope},
    )


class TestCreate:
    def test_create_returns_201_tenant_scoped(self, invoke, templates_backend, claims) -> None:
        resp = _create(invoke, claims)
        assert resp["statusCode"] == 201, resp["body"]
        data = resp["body"]["data"]
        assert data["name"] == "Ingest Pipeline"
        assert data["scope"] == "tenant"
        assert data["ownerTenantId"] == "t-1"
        assert data["origin"] == "internal"
        assert "template_id" not in data  # camelCase boundary

    def test_duplicate_name_conflicts_018(self, invoke, templates_backend, claims) -> None:
        _create(invoke, claims)
        resp = _create(invoke, claims)
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-018"

    def test_same_name_other_tenant_is_allowed(self, invoke, templates_backend, claims) -> None:
        assert _create(invoke, claims, tenant="t-1")["statusCode"] == 201
        assert _create(invoke, claims, tenant="t-2")["statusCode"] == 201

    def test_platform_scope_requires_admin(self, invoke, templates_backend, claims) -> None:
        denied = _create(invoke, claims, scope="platform")
        assert denied["statusCode"] == 403
        assert denied["body"]["error"]["code"] == "TEMPLATE-003"
        # Platform scope is gated on the templates:admin PERMISSION (the
        # groups claim is deprecated and carries no authorization weight).
        allowed = _create(invoke, claims, scope="platform", permissions=AUTHOR + ",templates:admin")
        assert allowed["statusCode"] == 201
        assert allowed["body"]["data"]["scope"] == "platform"

    def test_viewer_without_create_permission_denied(
        self, invoke, templates_backend, claims
    ) -> None:
        resp = invoke(
            "POST",
            "/templates",
            claims=claims(permissions="templates:list"),
            body={"name": "X", "domain": "prompt"},
        )
        assert resp["statusCode"] == 403


class TestUpdate:
    def test_update_metadata_and_draft(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        resp = invoke(
            "PUT",
            f"/templates/{template_id}",
            claims=claims(permissions=AUTHOR),
            body={
                "description": "Now documented",
                "body": {"nodes": []},
                "variables": {"env": {"type": "string", "required": True}},
            },
        )
        assert resp["statusCode"] == 200, resp["body"]
        assert resp["body"]["data"]["description"] == "Now documented"
        draft = deps.repo().get_draft("t-1", template_id)
        assert draft["body"] == {"nodes": []}
        # Stored normalized: the map key is stamped as ``name`` and the declaration
        # defaults are materialized, so the version snapshot is unambiguous.
        assert draft["variables"] == {
            "env": {
                "name": "env",
                "type": "string",
                "required": True,
                "substitute_into": "body",
            }
        }

    def test_body_with_fractional_numbers_is_stored_and_published_exactly(
        self, invoke, templates_backend, claims
    ) -> None:
        """A draft body carrying floats stores, and publishes numerically intact.

        Regression: saving a real pipeline graph as a template 500'd on the first
        fractional value in it (``confidence: 1.0``) because boto3 rejects Python
        floats. The failure surfaced as a bare "Internal server error", and
        because publishing reads the *stored* draft, the next
        ``POST /versions`` then froze an empty body into an immutable version —
        an unusable template with no visible cause.
        """
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        graph = {
            "nodes": [
                {
                    "instanceId": "n_rel",
                    "nodeType": "build-entity-relationship",
                    "configuration": {"metadata": {"confidence": 1.0}, "threshold": 0.85},
                }
            ],
            "edges": [],
            "settings": {"timeout": 900, "autoStart": False},
        }
        stored = invoke(
            "PUT",
            f"/templates/{template_id}",
            claims=claims(permissions=AUTHOR),
            body={"body": graph},
        )
        assert stored["statusCode"] == 200, stored["body"]
        assert deps.repo().get_draft("t-1", template_id)["body"] == graph

        published = invoke(
            "POST",
            f"/templates/{template_id}/versions",
            claims=claims(permissions=AUTHOR),
            body={"version": "1.0.0"},
        )
        assert published["statusCode"] == 201, published["body"]

        # The published artifact is what an import replays, so its numbers must
        # still be numbers — a Decimal serialized with ``default=str`` would land
        # as the string "1.0" and the instantiated pipeline would carry a string
        # where its node manifest requires a number.
        body_key = published["body"]["data"]["bodyS3Key"]
        artifact = deps.artifact_store().get_json(body_key)
        assert artifact == graph
        node_config = artifact["nodes"][0]["configuration"]
        assert node_config["metadata"]["confidence"] == 1
        assert not isinstance(node_config["metadata"]["confidence"], str)
        assert isinstance(node_config["threshold"], float)
        assert isinstance(artifact["settings"]["timeout"], int)
        assert artifact["settings"]["autoStart"] is False

    def test_update_missing_returns_404(self, invoke, templates_backend, claims) -> None:
        resp = invoke(
            "PUT",
            "/templates/tmpl-missing",
            claims=claims(permissions=AUTHOR),
            body={"description": "x"},
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_cross_tenant_update_is_404(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims, tenant="t-1")["body"]["data"]["templateId"]
        resp = invoke(
            "PUT",
            f"/templates/{template_id}",
            claims=claims(tenant="t-2", permissions=AUTHOR),
            body={"description": "x"},
        )
        assert resp["statusCode"] == 404


class TestDelete:
    def test_soft_delete_returns_204(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        resp = invoke("DELETE", f"/templates/{template_id}", claims=claims(permissions=AUTHOR))
        assert resp["statusCode"] == 204
        assert deps.repo().get_internal_template("t-1", template_id).is_deleted is True

    def test_platform_delete_requires_admin(self, invoke, templates_backend, claims) -> None:
        template_id = _create(
            invoke, claims, scope="platform", permissions=AUTHOR + ",templates:admin"
        )["body"]["data"]["templateId"]
        denied = invoke("DELETE", f"/templates/{template_id}", claims=claims(permissions=AUTHOR))
        assert denied["statusCode"] == 403


class TestVersioning:
    def test_publish_versions_and_history(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]

        v1 = invoke(
            "POST",
            f"/templates/{template_id}/versions",
            claims=claims(permissions=AUTHOR),
            body={"version": "1.0.0", "release_notes": "init"},
        )
        assert v1["statusCode"] == 201
        assert v1["body"]["data"]["isBreaking"] is False

        v2 = invoke(
            "POST",
            f"/templates/{template_id}/versions",
            claims=claims(permissions=AUTHOR),
            body={"version": "2.0.0"},
        )
        assert v2["statusCode"] == 201
        assert v2["body"]["data"]["isBreaking"] is True  # MAJOR bump

        history = invoke(
            "GET", f"/templates/{template_id}/versions", claims=claims(permissions=AUTHOR)
        )
        versions = [i["version"] for i in history["body"]["data"]["items"]]
        assert versions == ["2.0.0", "1.0.0"]  # newest-first

    def test_change_kind_is_derived_from_the_version_it_supersedes(
        self, invoke, templates_backend, claims
    ) -> None:
        """A back-port to the 1.x line after 2.0.0 exists is a fix, not a breaking change."""
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        kinds = {}
        for version in ("1.0.0", "2.0.0", "1.0.1", "1.1.0"):
            resp = invoke(
                "POST",
                f"/templates/{template_id}/versions",
                claims=claims(permissions=AUTHOR),
                body={"version": version},
            )
            assert resp["statusCode"] == 201, resp["body"]
            kinds[version] = resp["body"]["data"]["changeKind"]
        assert kinds == {
            "1.0.0": "feature",
            "2.0.0": "breaking",
            "1.0.1": "fix",
            "1.1.0": "feature",
        }

    def test_modifying_published_version_409(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        body = {"version": "1.0.0"}
        assert (
            invoke(
                "POST",
                f"/templates/{template_id}/versions",
                claims=claims(permissions=AUTHOR),
                body=body,
            )["statusCode"]
            == 201
        )
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions",
            claims=claims(permissions=AUTHOR),
            body=body,
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-019"

    def test_get_missing_version_404(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        resp = invoke(
            "GET", f"/templates/{template_id}/versions/9.9.9", claims=claims(permissions=AUTHOR)
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"

    def test_invalid_version_string_400(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["body"]["data"]["templateId"]
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions",
            claims=claims(permissions=AUTHOR),
            body={"version": "not-semver"},
        )
        assert resp["statusCode"] == 400
        assert resp["body"]["error"]["code"] == "TEMPLATE-004"


class TestShippedLibraryIsServiceWriteOnly:
    """``TENANT#SYSTEM`` holds everything shipped in ``extensions/templates/``.

    It is readable by every tenant subject to availability, but no JWT caller
    writes it — not even a platform admin. The shipped library is maintained by
    release, through the IAM publish routes and the deploy seeder.
    """

    SEEDED = "default-video-pipeline"

    def _seed_system_template(self):
        from domain.models import InternalTemplate, TemplateVersion
        from domain.partitions import SYSTEM_TENANT_ID

        repo = deps.repo()
        repo.put_internal_template(
            SYSTEM_TENANT_ID,
            InternalTemplate(
                template_id=self.SEEDED,
                name="Default Video Pipeline",
                domain="pipeline",
                current_version="1.2.2",
                latest_version="1.2.2",
                draft_present=False,
            ),
        )
        repo.put_template_version(
            SYSTEM_TENANT_ID,
            TemplateVersion(template_id=self.SEEDED, version="1.2.2", domain="pipeline"),
        )

    def test_update_is_refused_even_for_a_platform_admin(
        self, invoke, templates_backend, claims
    ) -> None:
        self._seed_system_template()
        resp = invoke(
            "PUT",
            f"/templates/{self.SEEDED}",
            claims=claims(permissions=AUTHOR + ",templates:admin"),
            body={"description": "hijacked"},
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"

    def test_delete_is_refused_even_for_a_platform_admin(
        self, invoke, templates_backend, claims
    ) -> None:
        self._seed_system_template()
        resp = invoke(
            "DELETE",
            f"/templates/{self.SEEDED}",
            claims=claims(permissions=AUTHOR + ",templates:admin"),
        )
        assert resp["statusCode"] == 403

    def test_publishing_a_version_over_it_is_refused(
        self, invoke, templates_backend, claims
    ) -> None:
        self._seed_system_template()
        resp = invoke(
            "POST",
            f"/templates/{self.SEEDED}/versions",
            claims=claims(permissions=AUTHOR + ",templates:admin"),
            body={"version": "9.0.0", "release_notes": "hijacked"},
        )
        assert resp["statusCode"] == 403

    def test_an_ordinary_tenant_can_still_read_it(self, invoke, templates_backend, claims) -> None:
        """Service-write-only is a *write* rule; the shared library stays readable."""
        self._seed_system_template()
        listed = invoke(
            "GET",
            f"/templates/{self.SEEDED}/versions",
            claims=claims(tenant="t-9", permissions="templates:read"),
        )
        assert listed["statusCode"] == 200, listed["body"]
        assert [v["version"] for v in listed["body"]["data"]["items"]] == ["1.2.2"]
        one = invoke(
            "GET",
            f"/templates/{self.SEEDED}/versions/1.2.2",
            claims=claims(tenant="t-9", permissions="templates:read"),
        )
        assert one["statusCode"] == 200
        assert one["body"]["data"]["version"] == "1.2.2"
