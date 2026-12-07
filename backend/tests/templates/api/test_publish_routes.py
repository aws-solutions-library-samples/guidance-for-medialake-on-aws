"""Tests for the IAM-only publish routes.

 (IAM-only publish), 8.1 (IAM principal) — a JWT
caller is rejected; a valid IAM publish compiles an immutable release and
persists it; a wrong-kind manifest is rejected with TEMPLATE-004.
"""

from __future__ import annotations

import base64
import copy

import deps
import pytest


def _standalone() -> dict:
    return copy.deepcopy(
        {
            "api_version": "medialake.templates/v1",
            "kind": "StandaloneResource",
            "metadata": {
                "standalone_resource_id": "review-system-prompt",
                "name": "Review System Prompt",
                "kind": "prompt",
            },
            "spec": {
                "declared_version": "3.1.2",
                "body": {"content_type": "application/yaml", "path": "body.yaml"},
                "variables": [{"name": "max_words", "type": "number", "default": 200}],
            },
        }
    )


def _package() -> dict:
    return copy.deepcopy(
        {
            "api_version": "medialake.templates/v1",
            "kind": "TemplatePackage",
            "metadata": {"package_id": "sports-review-suite", "name": "Sports Review Suite"},
            "spec": {
                "availability": {"allowed_regions": ["us-east-1"]},
                "resources": [
                    {
                        "logical_id": "schema.review.output",
                        "kind": "schema",
                        "resource_ref": "review-output-schema",
                        "version_range": "^1.2.0",
                    },
                    {
                        "logical_id": "prompt.review.system",
                        "kind": "prompt",
                        "resource_ref": "review-system-prompt",
                        "version_range": "^3.1.0",
                        "dependencies": [{"type": "references", "target": "schema.review.output"}],
                    },
                ],
            },
        }
    )


_AVAILABLE = {
    "review-output-schema": ["1.2.0", "1.2.4"],
    "review-system-prompt": ["3.1.0", "3.1.2"],
}

_KINDS = {"review-output-schema": "schema", "review-system-prompt": "prompt"}


def _seed_referenced_releases() -> None:
    """Register the referenced releases, as the real publish order guarantees.

    The kind-consistency gate (TEMPLATE-009) reads each resolved
    release from the catalog, so a package publishes only after its resources.
    """
    from domain.models import StandaloneResourceRecord

    for ref, versions in _AVAILABLE.items():
        for version in versions:
            deps.repo().put_standalone_release(
                StandaloneResourceRecord(
                    standalone_resource_id=ref,
                    resource_version=version,
                    name=ref,
                    kind=_KINDS[ref],
                )
            )


class TestPublishPackage:
    def test_iam_publish_returns_201_and_persists(self, invoke, templates_backend) -> None:
        _seed_referenced_releases()
        resp = invoke(
            "POST",
            "/templates/packages/publish",
            body={
                "manifest": _package(),
                "version": "1.2.0",
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
                "available_resources": _AVAILABLE,
            },
        )
        assert resp["statusCode"] == 201, resp["body"]
        data = resp["body"]["data"]
        assert data["packageId"] == "sports-review-suite"
        assert data["packageReleaseVersion"] == "1.2.0"
        # camelCase at the wire boundary
        assert "package_id" not in data
        # canonical record persisted to DynamoDB
        assert deps.repo().get_package_release("sports-review-suite", "1.2.0") is not None

    def test_jwt_caller_is_rejected(self, invoke, templates_backend, claims) -> None:
        resp = invoke(
            "POST",
            "/templates/packages/publish",
            claims=claims(permissions="templates:publish"),
            body={
                "manifest": _package(),
                "version": "1.2.0",
                "available_resources": _AVAILABLE,
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"

    def test_service_principal_with_tenant_is_admitted(self, invoke, templates_backend) -> None:
        """The post-0.4 authorizer shape: ``principalType=service`` PLUS a tenant.

        Every service call now carries an explicit ``X-Tenant-ID`` (the
        authorizer fails closed without one), so a service context is no longer
        empty. Gating on "has a tenant" refused exactly the callers this gate
        admits: every hydrate call 403'd TEMPLATE-003 at deploy.
        """
        _seed_referenced_releases()
        resp = invoke(
            "POST",
            "/templates/packages/publish",
            claims={
                "principalType": "service",
                "principalId": "template-catalog-seeder",
                "tenantId": "default",
                "permissions": "templates:publish,templates:read",
            },
            body={
                "manifest": _package(),
                "version": "1.2.0",
                "available_resources": _AVAILABLE,
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert resp["statusCode"] == 201, resp["body"]

    def test_admin_jwt_caller_is_still_rejected(self, invoke, templates_backend, claims) -> None:
        # Even a platform admin user is not the IAM service principal.
        resp = invoke(
            "POST",
            "/templates/packages/publish",
            claims=claims(groups="Admins"),
            body={
                "manifest": _package(),
                "version": "1.2.0",
                "available_resources": _AVAILABLE,
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"

    def test_a_caller_with_no_stated_principal_is_rejected(self, invoke, templates_backend) -> None:
        """The gate no longer carries an empty-context escape hatch.

        It used to admit a caller with neither a user nor a tenant, for a pre-0.4 client
        generation that no longer exists — an unconditional bypass on a *publish*
        endpoint. API Gateway cannot produce that shape for an authorized request, so the
        only thing it admitted was a test fixture and anything that managed to reach the
        Lambda without an authorizer context.

        The shared api_middleware now rejects this shape one layer earlier —
        a user principal with no tenant context never reaches handler code.
        The rejection surfaces as a raised ForbiddenError (a loud
        defense-in-depth backstop: this shape only exists when the edge
        authorizer was bypassed or misconfigured).
        """
        from shared_utilities.exceptions import ForbiddenError

        with pytest.raises(ForbiddenError, match="Valid tenant context required"):
            invoke(
                "POST",
                "/templates/packages/publish",
                claims={},
                body={
                    "manifest": _package(),
                    "version": "1.2.0",
                    "release": {
                        "releasedAt": "2026-09-06",
                        "changeKind": "feature",
                        "notes": "test",
                    },
                    "available_resources": _AVAILABLE,
                },
            )

    def test_a_service_acting_on_behalf_of_a_user_is_admitted(
        self, invoke, templates_backend
    ) -> None:
        """A service that names the human it acts for is still a service.

        The authorizer now propagates the on-behalf-of actor into ``userId``, so this
        context carries BOTH a service principal type and a user id. The gate reads the
        type; a gate that read "has a user id ⇒ is an end user" would refuse it.
        """
        _seed_referenced_releases()
        resp = invoke(
            "POST",
            "/templates/packages/publish",
            claims={
                "principalType": "service",
                "principalId": "template-catalog-seeder",
                "tenantId": "default",
                "userId": "00000000-0000-0000-0000-000000000001",
                "permissions": "templates:publish,templates:read",
            },
            body={
                "manifest": _package(),
                "version": "1.2.0",
                "available_resources": _AVAILABLE,
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert resp["statusCode"] == 201, resp["body"]

    def test_republish_is_immutable(self, invoke, templates_backend) -> None:
        _seed_referenced_releases()
        body = {
            "manifest": _package(),
            "version": "1.2.0",
            "available_resources": _AVAILABLE,
            "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
        }
        assert invoke("POST", "/templates/packages/publish", body=body)["statusCode"] == 201
        resp = invoke("POST", "/templates/packages/publish", body=body)
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-010"

    def test_wrong_kind_manifest_is_rejected(self, invoke, templates_backend) -> None:
        resp = invoke(
            "POST",
            "/templates/packages/publish",
            body={
                "manifest": _standalone(),
                "version": "1.0.0",
                "available_resources": {},
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert resp["statusCode"] == 400
        assert resp["body"]["error"]["code"] == "TEMPLATE-004"


class TestPublishResource:
    def test_iam_publish_returns_201_and_persists(self, invoke, templates_backend) -> None:
        resp = invoke(
            "POST",
            "/templates/resources/publish",
            body={
                "manifest": _standalone(),
                "body_b64": base64.b64encode(b"name: prompt\nlimit: ${max_words}\n").decode(),
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert resp["statusCode"] == 201, resp["body"]
        data = resp["body"]["data"]
        assert data["standaloneResourceId"] == "review-system-prompt"
        assert data["resourceVersion"] == "3.1.2"
        record = deps.repo().get_standalone_release("review-system-prompt", "3.1.2")
        assert record is not None
        assert (
            deps.artifact_store().get_bytes(record.snapshot_s3_key)
            == b"name: prompt\nlimit: ${max_words}\n"
        )

    def test_jwt_caller_is_rejected(self, invoke, templates_backend, claims) -> None:
        resp = invoke(
            "POST",
            "/templates/resources/publish",
            claims=claims(permissions="templates:publish"),
            body={"manifest": _standalone(), "body_b64": base64.b64encode(b"x").decode()},
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"
