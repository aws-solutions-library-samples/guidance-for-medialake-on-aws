"""Author, publish and retire an internal template.

The draft's declaration surface (metadata, variables with name / type /
requiredness / default / enum / description, node integration requirements),
partition-derived scope, recorded authoring tenant + actor, name conflict, and a
mutable working copy that no published version reads.

Publishing freezes exactly what was authored, a second write to the
same version is refused, the breaking flag is derived from a MAJOR bump rather
than supplied, and the result is importable by exact version through the same
import engine as external content.

Retirement removes the template from circulation without erasing its
history.

"""

from __future__ import annotations

import deps
import pytest

AUTHOR = "templates:create,templates:update,templates:delete,templates:read"
ADMIN = AUTHOR + ",templates:admin"
IMPORTER = AUTHOR + ",templates:import"


def _create(invoke, claims, *, name="Ingest Pipeline", scope="tenant", permissions=AUTHOR, **kw):
    resp = invoke(
        "POST",
        "/templates",
        claims=claims(permissions=permissions, **kw),
        body={"name": name, "domain": "pipeline", "scope": scope},
    )
    assert resp["statusCode"] == 201, resp["body"]
    return resp["body"]["data"]


def _edit(invoke, claims, template_id, body, *, permissions=AUTHOR, **kw):
    return invoke(
        "PUT",
        f"/templates/{template_id}",
        claims=claims(permissions=permissions, **kw),
        body=body,
    )


def _publish(invoke, claims, template_id, version, *, summary="", permissions=AUTHOR):
    return invoke(
        "POST",
        f"/templates/{template_id}/versions",
        claims=claims(permissions=permissions),
        body={"version": version, "release_notes": summary},
    )


#: A full declaration exercising every field names.
FULL_VARIABLES = {
    "pipeline_name": {
        "type": "string",
        "required": True,
        "description": "Display name for the created pipeline",
        "substitute_into": "display_name",
    },
    "bucket": {
        "type": "string",
        "required": False,
        "default": "media-in",
        "description": "Source bucket",
    },
    "quality": {
        "type": "string",
        "default": "high",
        "enum": ["low", "high"],
        "description": "Encoder preset",
    },
}

NODE_REQUIREMENTS = [
    {
        "logical_node_ref": "nodes.slack_notify",
        "node_type": "slack",
        "version_range": "^1.0.0",
        "integration_bindings": [
            {
                "ref": "slack_creds",
                "provider": "slack",
                "auth_type": "oauth2",
                "required": True,
                "required_scopes": ["chat:write"],
            }
        ],
    }
]


# ---------------------------------------------------------------------------
# Create and edit a draft
# ---------------------------------------------------------------------------


class TestDraftDeclarationSurface:
    """the draft accepts the whole declaration surface, and only it."""

    def test_accepts_metadata_variables_and_node_requirements(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        resp = _edit(
            invoke,
            claims,
            template_id,
            {
                "description": "Ingest and notify",
                "category": "ingest",
                "tags": ["video", "slack"],
                "body": {"nodes": [{"id": "n1"}]},
                "variables": FULL_VARIABLES,
                "node_requirements": NODE_REQUIREMENTS,
            },
        )
        assert resp["statusCode"] == 200, resp["body"]
        data = resp["body"]["data"]
        assert data["description"] == "Ingest and notify"
        assert data["category"] == "ingest"
        assert data["tags"] == ["video", "slack"]

        draft = deps.repo().get_draft("t-1", template_id)
        assert draft["body"] == {"nodes": [{"id": "n1"}]}

        # Every declared field survives, and the map key is stamped as ``name``.
        quality = draft["variables"]["quality"]
        assert quality["name"] == "quality"
        assert quality["type"] == "string"
        assert quality["default"] == "high"
        assert quality["enum"] == ["low", "high"]
        assert quality["description"] == "Encoder preset"
        # Declared substitution surface is preserved — it cannot be inferred from
        # the body, so losing it would silently retarget the variable.
        assert draft["variables"]["pipeline_name"]["substitute_into"] == "display_name"
        assert draft["variables"]["pipeline_name"]["required"] is True

        requirement = draft["node_requirements"][0]
        assert requirement["logical_node_ref"] == "nodes.slack_notify"
        assert requirement["node_type"] == "slack"
        assert requirement["version_range"] == "^1.0.0"
        binding = requirement["integration_bindings"][0]
        assert binding == {
            "ref": "slack_creds",
            "provider": "slack",
            "auth_type": "oauth2",
            "required": True,
            "required_scopes": ["chat:write"],
        }

    def test_misspelled_declaration_field_is_refused_not_dropped(
        self, invoke, templates_backend, claims
    ) -> None:
        """A typo in a declaration must fail loudly.

        Nothing downstream re-validates an authored declaration — publishing
        snapshots the draft verbatim — so a silently-dropped ``enumm`` would leave
        the author believing a constraint exists that no import ever enforces.
        """
        template_id = _create(invoke, claims)["templateId"]
        resp = _edit(
            invoke,
            claims,
            template_id,
            {"variables": {"quality": {"type": "string", "enumm": ["low", "high"]}}},
        )
        assert resp["statusCode"] == 400, resp["body"]

    def test_node_requirement_missing_its_ref_is_refused(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        resp = _edit(
            invoke,
            claims,
            template_id,
            {"node_requirements": [{"node_type": "slack", "version_range": "^1.0.0"}]},
        )
        assert resp["statusCode"] == 400, resp["body"]

    def test_declarations_reach_the_import_engine_as_requirements(
        self, invoke, templates_backend, claims
    ) -> None:
        """ "for import-time resolution" — the declaration is load-bearing.

        The draft's node requirements have to arrive at the planner or the whole
        field is decoration: the import would land a pipeline configured against a
        credential nobody was ever asked for.
        """
        from infra.plan_loader import load_plan_source

        template_id = _create(invoke, claims)["templateId"]
        _edit(
            invoke,
            claims,
            template_id,
            {"variables": FULL_VARIABLES, "node_requirements": NODE_REQUIREMENTS},
        )
        assert _publish(invoke, claims, template_id, "1.0.0")["statusCode"] == 201

        loaded = load_plan_source(
            deps.repo(),
            plane="internal_template",
            entry_id=template_id,
            version="1.0.0",
            tenant_id="t-1",
        )
        assert [r.logical_node_ref for r in loaded.source.node_requirements] == [
            "nodes.slack_notify"
        ]
        assert loaded.source.node_requirements[0].integration_bindings[0].provider == "slack"


class TestScopeAndProvenance:
    """partition placement, and what the record remembers."""

    def test_tenant_scope_lands_in_the_authoring_partition(
        self, invoke, templates_backend, claims
    ) -> None:
        data = _create(invoke, claims, tenant="t-7")
        assert data["ownerTenantId"] == "t-7"
        assert data["scope"] == "tenant"
        assert deps.repo().get_internal_template("t-7", data["templateId"]) is not None

    def test_platform_scope_records_the_authoring_tenant_and_actor(
        self, invoke, templates_backend, claims
    ) -> None:
        data = _create(
            invoke, claims, scope="platform", permissions=ADMIN, tenant="t-7", user="u-9"
        )
        # Governed by PLATFORM...
        assert data["ownerTenantId"] == "PLATFORM"
        assert data["scope"] == "platform"
        # ...but the record still knows who authored it. Without this the tenant is
        # unrecoverable: the partition is PLATFORM for every platform-scope template.
        assert data["authoringTenantId"] == "t-7"
        assert data["createdBy"] == "u-9"
        stored = deps.repo().get_internal_template("PLATFORM", data["templateId"])
        assert stored.authoring_tenant_id == "t-7"
        assert stored.created_by == "u-9"

    def test_scope_is_derived_from_the_partition_not_written(
        self, invoke, templates_backend, claims
    ) -> None:
        """``scope`` is computed, so it cannot disagree with the partition."""
        data = _create(invoke, claims, scope="platform", permissions=ADMIN)
        stored = deps.repo().get_internal_template("PLATFORM", data["templateId"])
        assert stored.scope == "platform"

        raw = deps.repo().table.get_item(
            Key={"PK": "TENANT#PLATFORM", "SK": f"TEMPLATE#{data['templateId']}#META"}
        )["Item"]
        assert "scope" not in raw
        assert "owner_tenant_id" not in raw
        # Provenance, by contrast, IS persisted — the partition cannot derive it.
        assert raw["authoring_tenant_id"] == "t-1"

    def test_authoring_tenant_is_not_patchable(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims, tenant="t-7")["templateId"]
        deps.repo().update_internal_template(
            "t-7", template_id, {"authoring_tenant_id": "t-evil", "description": "x"}
        )
        stored = deps.repo().get_internal_template("t-7", template_id)
        assert stored.authoring_tenant_id == "t-7"
        assert stored.description == "x"

    def test_duplicate_name_in_the_same_tenant_and_domain_is_refused(
        self, invoke, templates_backend, claims
    ) -> None:
        _create(invoke, claims, name="Ingest")
        resp = invoke(
            "POST",
            "/templates",
            claims=claims(permissions=AUTHOR),
            body={"name": "Ingest", "domain": "pipeline", "scope": "tenant"},
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-018"

    def test_same_name_in_another_domain_is_allowed(
        self, invoke, templates_backend, claims
    ) -> None:
        _create(invoke, claims, name="Ingest")
        resp = invoke(
            "POST",
            "/templates",
            claims=claims(permissions=AUTHOR),
            body={"name": "Ingest", "domain": "prompt", "scope": "tenant"},
        )
        assert resp["statusCode"] == 201, resp["body"]


class TestDraftIsTheOnlyMutableCopy:
    """editing the working copy affects no published version."""

    def test_editing_after_publish_leaves_the_version_untouched(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        _edit(invoke, claims, template_id, {"body": {"v": 1}, "variables": FULL_VARIABLES})
        published = _publish(invoke, claims, template_id, "1.0.0", summary="first")
        assert published["statusCode"] == 201
        frozen_key = published["body"]["data"]["bodyS3Key"]
        frozen_body = deps.artifact_store().get_json(frozen_key)

        # Rewrite the draft completely.
        _edit(
            invoke,
            claims,
            template_id,
            {"body": {"v": 2}, "variables": {"only": {"type": "string", "default": "x"}}},
        )

        version = invoke(
            "GET", f"/templates/{template_id}/versions/1.0.0", claims=claims(permissions=AUTHOR)
        )["body"]["data"]
        assert {v["name"] for v in version["variables"]} == set(FULL_VARIABLES)
        assert version["releaseNotes"] == "first"
        assert deps.artifact_store().get_json(frozen_key) == frozen_body

        draft = deps.repo().get_draft("t-1", template_id)
        assert draft["body"] == {"v": 2}
        assert set(draft["variables"]) == {"only"}


# ---------------------------------------------------------------------------
# Publish a draft as an immutable version
# ---------------------------------------------------------------------------


class TestPublishFreezesTheDraft:
    def test_version_carries_the_release_notes_and_the_authored_declarations(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        _edit(
            invoke,
            claims,
            template_id,
            {
                "body": {"nodes": []},
                "variables": FULL_VARIABLES,
                "node_requirements": NODE_REQUIREMENTS,
            },
        )
        data = _publish(invoke, claims, template_id, "1.0.0", summary="initial cut")["body"]["data"]
        assert data["releaseNotes"] == "initial cut"
        by_name = {v["name"]: v for v in data["variables"]}
        assert by_name["quality"]["enum"] == ["low", "high"]
        assert data["nodeRequirements"][0]["logicalNodeRef"] == "nodes.slack_notify"

    def test_variable_names_survive_the_wire_verbatim(
        self, invoke, templates_backend, claims
    ) -> None:
        """A variable name is user data, so the camelCase mapper must not
        touch it. Served as a *value* rather than a map key, because the mapping is
        not reversible: a client that read ``pipelineName`` and wrote it back would
        rename the variable and leave the body substituting a token that is gone."""
        template_id = _create(invoke, claims)["templateId"]
        _edit(invoke, claims, template_id, {"variables": FULL_VARIABLES})
        data = _publish(invoke, claims, template_id, "1.0.0")["body"]["data"]
        names = [v["name"] for v in data["variables"]]
        assert "pipeline_name" in names
        assert "pipelineName" not in names
        # The declaration's own fields still follow the camelCase convention.
        by_name = {v["name"]: v for v in data["variables"]}
        assert by_name["pipeline_name"]["substituteInto"] == "display_name"

    def test_second_write_to_the_same_version_is_refused(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        assert _publish(invoke, claims, template_id, "1.0.0")["statusCode"] == 201
        _edit(invoke, claims, template_id, {"body": {"changed": True}})
        again = _publish(invoke, claims, template_id, "1.0.0", summary="sneak")
        assert again["statusCode"] == 409
        assert again["body"]["error"]["code"] == "TEMPLATE-019"

    @pytest.mark.parametrize(
        ("first", "second", "breaking"),
        [
            ("1.0.0", "1.0.1", False),  # PATCH
            ("1.0.0", "1.1.0", False),  # MINOR
            ("1.0.0", "2.0.0", True),  # MAJOR
        ],
    )
    def test_breaking_flag_derives_from_a_major_bump(
        self, invoke, templates_backend, claims, first, second, breaking
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        assert _publish(invoke, claims, template_id, first)["body"]["data"]["isBreaking"] is False
        data = _publish(invoke, claims, template_id, second)["body"]["data"]
        assert data["isBreaking"] is breaking

    def test_breaking_flag_is_not_caller_supplied(self, invoke, templates_backend, claims) -> None:
        template_id = _create(invoke, claims)["templateId"]
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions",
            claims=claims(permissions=AUTHOR),
            body={"version": "2.0.0", "is_breaking": True},
        )
        # The field is not part of the contract at all — an attempt to supply it is
        # refused rather than quietly ignored, so a caller cannot believe it worked.
        assert resp["statusCode"] == 400, resp["body"]

    def test_back_porting_an_older_line_is_not_breaking_and_does_not_move_latest(
        self, invoke, templates_backend, claims
    ) -> None:
        """``latest`` means highest, not most-recently-written.

        A 1.1.0 published after 2.0.0 exists is a back-port. Reading "the last
        version written" would call it breaking *and* walk the latest pointer
        backwards, which is what every version-currency check reads.
        """
        template_id = _create(invoke, claims)["templateId"]
        _publish(invoke, claims, template_id, "1.0.0")
        _publish(invoke, claims, template_id, "2.0.0")
        backport = _publish(invoke, claims, template_id, "1.1.0")
        assert backport["statusCode"] == 201
        assert backport["body"]["data"]["isBreaking"] is False

        stored = deps.repo().get_internal_template("t-1", template_id)
        assert stored.latest_version == "2.0.0"
        assert stored.current_version == "2.0.0"


class TestPublishedVersionIsImportable:
    """through the same engine as external content, by exact version."""

    def _authored(self, invoke, claims):
        template_id = _create(invoke, claims)["templateId"]
        _edit(invoke, claims, template_id, {"body": {"nodes": []}, "variables": FULL_VARIABLES})
        _publish(invoke, claims, template_id, "1.0.0")
        _publish(invoke, claims, template_id, "2.0.0")
        return template_id

    def test_preview_resolves_the_exact_version_asked_for(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = self._authored(invoke, claims)
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions/1.0.0/preview",
            claims=claims(permissions=IMPORTER),
            body={},
        )
        assert resp["statusCode"] == 200, resp["body"]
        plan = resp["body"]["data"]["plan"]
        # Not 2.0.0 — an exact version request is pinned, not resolved to latest.
        assert plan["entry"]["version"] == "1.0.0"
        assert plan["entry"]["plane"] == "internal_template"
        assert plan["entry"]["entryId"] == template_id

    def test_the_plan_is_the_same_shape_external_content_produces(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = self._authored(invoke, claims)
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions/1.0.0/preview",
            claims=claims(permissions=IMPORTER),
            body={},
        )
        plan = resp["body"]["data"]["plan"]
        # One engine means one document: the same keys the package/resource planes
        # emit, produced by the same planner rather than a parallel internal path.
        for key in ("entry", "resources", "variables", "levels"):
            assert key in plan, plan.keys()
        assert [r["kind"] for r in plan["resources"]] == ["pipeline"]

    def test_a_missing_version_is_404_not_a_silent_fallback(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = self._authored(invoke, claims)
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions/9.9.9/preview",
            claims=claims(permissions=IMPORTER),
            body={},
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"


# ---------------------------------------------------------------------------
# Retire a template
# ---------------------------------------------------------------------------


class TestRetirement:
    def _retired(self, invoke, claims):
        template_id = _create(invoke, claims)["templateId"]
        _edit(invoke, claims, template_id, {"body": {"nodes": []}})
        _publish(invoke, claims, template_id, "1.0.0", summary="shipped")
        assert (
            invoke("DELETE", f"/templates/{template_id}", claims=claims(permissions=AUTHOR))[
                "statusCode"
            ]
            == 204
        )
        return template_id

    def test_record_and_versions_are_retained_with_the_decision(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = self._retired(invoke, claims)
        repo = deps.repo()
        stored = repo.get_internal_template("t-1", template_id)
        assert stored.is_deleted is True
        # Retained *for audit* means the decision too, not only its effect.
        assert stored.deleted_by == "u-1"
        assert stored.deleted_at
        version = repo.get_template_version("t-1", template_id, "1.0.0")
        assert version is not None
        assert version.release_notes == "shipped"

    def test_it_disappears_from_a_tenant_listing(self, invoke, templates_backend, claims) -> None:
        template_id = self._retired(invoke, claims)
        listed, _ = deps.repo().list_internal_templates_by_tenant("t-1")
        assert template_id not in [t.template_id for t in listed]

    def test_the_projector_drops_it_from_browse(self, invoke, templates_backend, claims) -> None:
        """The browse read model is the surface "retire means it disappears" is about."""
        from workers.opensearch_projector.handler import _process_record

        template_id = self._retired(invoke, claims)
        raw = deps.repo().table.get_item(
            Key={"PK": "TENANT#t-1", "SK": f"TEMPLATE#{template_id}#META"}
        )["Item"]

        class _Gateway:
            def __init__(self):
                self.deleted: list[str] = []
                self.upserted: list[dict] = []

            def delete(self, doc_id):
                self.deleted.append(doc_id)

            def upsert(self, doc):
                self.upserted.append(doc)

        gateway = _Gateway()
        _process_record(
            {
                "eventName": "MODIFY",
                "dynamodb": {"NewImage": _as_ddb(raw)},
            },
            gateway,
        )
        assert gateway.upserted == []
        assert gateway.deleted == [f"internal_template:t-1:{template_id}"]

    @pytest.mark.parametrize(
        "path",
        ["", "/versions", "/versions/1.0.0"],
    )
    def test_every_read_by_id_is_not_found(self, invoke, templates_backend, claims, path) -> None:
        template_id = self._retired(invoke, claims)
        method = "PUT" if path == "" else "GET"
        resp = invoke(
            method,
            f"/templates/{template_id}{path}",
            claims=claims(permissions=AUTHOR),
            body={"description": "x"} if method == "PUT" else None,
        )
        assert resp["statusCode"] == 404, resp["body"]
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_it_cannot_be_imported(self, invoke, templates_backend, claims) -> None:
        template_id = self._retired(invoke, claims)
        resp = invoke(
            "POST",
            f"/templates/{template_id}/versions/1.0.0/preview",
            claims=claims(permissions=IMPORTER),
            body={},
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_an_existing_imports_lineage_still_resolves_to_the_exact_source_version(
        self, invoke, templates_backend, claims
    ) -> None:
        """retirement removes the template from circulation, not from history.

        This is the half of soft-delete that a hard delete would break: an operator
        looking at a live pipeline months later still needs to learn which template
        version produced it, and "the template was deleted" is not an answer that
        helps anyone.
        """
        from domain.import_job import RunParameters
        from domain.import_state import JobState

        template_id = _create(invoke, claims)["templateId"]
        _edit(invoke, claims, template_id, {"body": {"nodes": []}})
        _publish(invoke, claims, template_id, "1.4.0", summary="shipped")

        imports = deps.imports_repo()
        job = imports.create_job(
            tenant_id="t-1",
            run_parameters=RunParameters(
                entry={
                    "plane": "internal_template",
                    "entry_id": template_id,
                    "version": "1.4.0",
                },
                plan={"resources": [{"resource_logical_id": "app", "destination": "pipelines"}]},
            ),
            resource_states={
                "app": {
                    "create_status": "pending",
                    "rollback_status": "none",
                    "runtime_resource_id": None,
                    "possibly_created": False,
                }
            },
            performed_by="u-1",
        )
        current = imports.transition(
            tenant_id="t-1",
            job_id=job.job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        imports.transition(
            tenant_id="t-1",
            job_id=job.job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=current.version,
        )
        imports.set_resource_state(
            tenant_id="t-1",
            job_id=job.job_id,
            resource_logical_id="app",
            create_status="created",
            runtime_resource_id="pipe-retired",
        )

        assert (
            invoke("DELETE", f"/templates/{template_id}", claims=claims(permissions=AUTHOR))[
                "statusCode"
            ]
            == 204
        )

        lineage = invoke(
            "GET",
            "/templates/lineage/pipelines/pipe-retired",
            claims=claims(permissions="templates:read"),
        )
        assert lineage["statusCode"] == 200, lineage["body"]
        data = lineage["body"]["data"]
        assert data["plane"] == "internal_template"
        assert data["entryId"] == template_id
        assert data["entryVersion"] == "1.4.0"

    def test_retirement_frees_the_name_for_reuse(self, invoke, templates_backend, claims) -> None:
        """Out of circulation, so the name is available again — a retired template
        is not a permanent reservation on a name its author no longer uses."""
        self._retired(invoke, claims)
        resp = invoke(
            "POST",
            "/templates",
            claims=claims(permissions=AUTHOR),
            body={"name": "Ingest Pipeline", "domain": "pipeline", "scope": "tenant"},
        )
        assert resp["statusCode"] == 201, resp["body"]


def _as_ddb(item: dict) -> dict:
    """Serialize a deserialized DynamoDB item back into stream-image shape."""
    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    return {k: serializer.serialize(v) for k, v in item.items()}


class TestAVersionReadReportsDerivedRequiredness:
    """The internal-template plane must answer "must I supply this" the same way.

    Requiredness is derived — declared required, **or** no default — because a variable
    that is optional with no value has no defined substitution. This read served the
    stored ``required`` field, so a no-default variable that did not say ``required``
    came back "Optional" while an import of that exact version parked on it.

    The name-keyed→list conversion this read already does is the other half of the same
    contract, and is covered by ``TestDraftIsTheOnlyMutableCopy`` above: names are
    author-authored keys and the API camelCases keys, so they ride as *values*.
    """

    def test_a_no_default_variable_comes_back_required(
        self, invoke, templates_backend, claims
    ) -> None:
        template_id = _create(invoke, claims)["templateId"]
        _edit(
            invoke,
            claims,
            template_id,
            {
                "body": {"nodes": []},
                "variables": {
                    # Silent about requiredness, and no default.
                    "target_bucket_name": {"type": "string"},
                    "tone": {"type": "string", "default": "neutral"},
                },
            },
        )
        assert _publish(invoke, claims, template_id, "1.0.0")["statusCode"] == 201

        version = invoke(
            "GET", f"/templates/{template_id}/versions/1.0.0", claims=claims(permissions=AUTHOR)
        )
        assert version["statusCode"] == 200, version["body"]
        variables = {v["name"]: v for v in version["body"]["data"]["variables"]}

        assert variables["target_bucket_name"]["required"] is True
        assert variables["target_bucket_name"]["hasDefault"] is False
        assert variables["tone"]["required"] is False
        assert variables["tone"]["default"] == "neutral"

    def test_the_version_list_agrees_with_the_version_read(
        self, invoke, templates_backend, claims
    ) -> None:
        """Three reads serve versions; all three go through one renderer.

        A list that reported requiredness differently from the detail read would be the
        same defect one endpoint over.
        """
        template_id = _create(invoke, claims)["templateId"]
        _edit(
            invoke,
            claims,
            template_id,
            {"body": {"nodes": []}, "variables": {"target_bucket_name": {"type": "string"}}},
        )
        published = _publish(invoke, claims, template_id, "1.0.0")
        assert published["statusCode"] == 201, published["body"]

        listed = invoke(
            "GET", f"/templates/{template_id}/versions", claims=claims(permissions=AUTHOR)
        )
        assert listed["statusCode"] == 200, listed["body"]
        from_list = {v["name"]: v for v in listed["body"]["data"]["items"][0]["variables"]}
        from_create = {v["name"]: v for v in published["body"]["data"]["variables"]}

        assert from_list["target_bucket_name"]["required"] is True
        assert from_create["target_bucket_name"]["required"] is True
