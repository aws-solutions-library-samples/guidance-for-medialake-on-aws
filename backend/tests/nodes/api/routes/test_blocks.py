"""Block API routes — save a selection, list, read, tombstone.

Mirrors the preset route tests. The things worth pinning: member configuration
reaches the client verbatim (the serializer would camelCase manifest field
names), a tombstone is invisible to the list and visible by id, and a system
block refuses deletion through the API.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_src = str(Path(__file__).resolve().parents[4] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.blocks import Block, BlockEdge, BlockMember, BlockOrigin  # noqa: E402


def _api_event(method: str, path: str, *, body: dict | None = None, path_params=None, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params,
        "queryStringParameters": query or {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "r",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _resolve(method: str, path: str, **kw):
    from nodes.api.routes.blocks import app

    return app.resolve(_api_event(method, path, **kw), None)


def _body(resp):
    return json.loads(resp["body"])


def _code(resp):
    b = _body(resp)
    return b.get("error", {}).get("code") or b.get("code", "")


def _ctx(tenant_id="tenant-a"):
    ctx = MagicMock()
    ctx.tenant_id = tenant_id
    ctx.user_id = "user-1"
    return ctx


def _members():
    return [
        BlockMember(
            member_id="m1",
            node_type="align-words-submit",
            version="1.0.0",
            alias="align_submit",
            position={"x": 300, "y": 100},
            configuration={"source_words": "{{nodes.transcribe.output.words}}"},
        ),
        BlockMember(
            member_id="m2",
            node_type="wait-for-async-job",
            version="1.0.0",
            alias="wait_align",
            position={"x": 560, "y": 100},
            configuration={"job_id": "{{nodes.align_submit.output.job_id}}"},
        ),
    ]


def _edges():
    return [BlockEdge(source="m1", source_handle="job", target="m2", target_handle="job")]


def _block(**over) -> Block:
    base = {
        "block_id": "async-align-abc12345",
        "name": "Async align",
        "members": _members(),
        "edges": _edges(),
        "origin": BlockOrigin.TENANT,
        "owner_tenant_id": "tenant-a",
    }
    base.update(over)
    return Block(**base)


def _catalog_with(*versions: tuple[str, str]):
    """A NodeRepository stub that knows exactly these (node_type, version) pairs."""
    nodes = MagicMock()

    def get_version(node_type, version):
        if (node_type, version) not in versions:
            return None
        nv = MagicMock()
        nv.connections = {
            "inputs": [{"name": "job", "kinds": ["job"], "label": "Job"}],
            "outputs": [
                {"name": "job", "kinds": ["job"], "label": "Job"},
                {"name": "failure", "kinds": ["error"], "label": "Failure"},
            ],
        }
        return nv

    nodes.get_version.side_effect = get_version
    return nodes


class TestList:
    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_lists_the_caller_scope_with_configuration_verbatim(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.list_blocks.return_value = [_block()]

        resp = _resolve("GET", "/nodes/blocks")

        assert resp["statusCode"] == 200
        items = _body(resp)["data"]["items"]
        assert items[0]["blockId"] == "async-align-abc12345"
        # Opaque member configuration keeps its manifest field names.
        assert "source_words" in items[0]["members"][0]["configuration"]
        repo.list_blocks.assert_called_once_with(tenant_id="tenant-a", include_deprecated=False)

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_translation_keys_are_served_verbatim(self, repo, ctx):
        """Text paths hold preset ids with underscores; a case conversion would rename them."""
        ctx.return_value = _ctx()
        fr = {"name": "Aligner", "presets.speech_aws.name": "Parole"}
        repo.list_blocks.return_value = [_block(translations={"fr": fr})]

        items = _body(_resolve("GET", "/nodes/blocks"))["data"]["items"]

        assert items[0]["translations"] == {"fr": fr}


class TestRead:
    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_a_tombstone_is_readable_by_id_for_provenance(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = _block(deleted=True, deleted_at="2026-09-24T00:00:00Z")

        resp = _resolve(
            "GET",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
        )

        assert resp["statusCode"] == 200
        assert _body(resp)["data"]["deleted"] is True
        repo.get_block.assert_called_once_with(
            "async-align-abc12345", tenant_id="tenant-a", include_deleted=True
        )

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_unknown_is_404(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = None
        resp = _resolve("GET", "/nodes/blocks/nope", path_params={"block_id": "nope"})
        assert resp["statusCode"] == 404 and _code(resp) == "BLOCK_001_NOT_FOUND"


class TestSave:
    def _payload(self):
        return {
            "name": "Async align",
            "description": "Submit, wait, collect.",
            "members": [m.model_dump(mode="json") for m in _members()],
            "edges": [e.model_dump(mode="json") for e in _edges()],
        }

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._nodes")
    @patch("nodes.api.routes.blocks._repo")
    def test_saves_rebased_with_derived_ports_and_provenance(self, repo, nodes, ctx):
        ctx.return_value = _ctx()
        nodes.get_version.side_effect = _catalog_with(
            ("align-words-submit", "1.0.0"), ("wait-for-async-job", "1.0.0")
        ).get_version
        repo.create_tenant_block.side_effect = lambda b, tenant_id: b

        resp = _resolve("POST", "/nodes/blocks", body=self._payload())

        assert resp["statusCode"] == 201, _body(resp)
        saved: Block = repo.create_tenant_block.call_args.args[0]
        assert repo.create_tenant_block.call_args.kwargs == {"tenant_id": "tenant-a"}
        # Re-based: the leftmost member is now at x=0, relative layout kept.
        assert [m.position for m in saved.members] == [{"x": 0.0, "y": 0.0}, {"x": 260.0, "y": 0.0}]
        # Derived: m1's `job` input is unconnected → a Need; m2's `job` output → a Give.
        assert [(p.member_id, p.handle) for p in saved.inputs] == [("m1", "job")]
        assert [(p.member_id, p.handle) for p in saved.outputs] == [("m2", "job")]
        assert saved.created_by == "user-1"
        assert saved.block_id.startswith("async-align-")

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._nodes")
    @patch("nodes.api.routes.blocks._repo")
    def test_refuses_a_member_the_catalog_cannot_resolve(self, repo, nodes, ctx):
        ctx.return_value = _ctx()
        nodes.get_version.side_effect = _catalog_with(("align-words-submit", "1.0.0")).get_version

        resp = _resolve("POST", "/nodes/blocks", body=self._payload())

        assert resp["statusCode"] == 422 and _code(resp) == "BLOCK_002_UNKNOWN_MEMBER"
        assert "wait-for-async-job@1.0.0" in _body(resp)["error"]["message"]
        repo.create_tenant_block.assert_not_called()

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._nodes")
    @patch("nodes.api.routes.blocks._repo")
    def test_one_member_is_rejected_by_the_domain(self, repo, nodes, ctx):
        ctx.return_value = _ctx()
        payload = self._payload()
        payload["members"] = payload["members"][:1]
        payload["edges"] = []

        resp = _resolve("POST", "/nodes/blocks", body=payload)

        assert resp["statusCode"] in (400, 422)
        repo.create_tenant_block.assert_not_called()


class TestDelete:
    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_tombstones_a_tenant_block(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = _block()
        repo.delete_tenant_block.return_value = True

        resp = _resolve(
            "DELETE",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
        )

        assert resp["statusCode"] == 200 and _body(resp)["data"]["deleted"] is True
        repo.delete_tenant_block.assert_called_once_with(
            "async-align-abc12345", tenant_id="tenant-a"
        )

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_a_system_block_cannot_be_deleted_through_the_api(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = _block(origin=BlockOrigin.SYSTEM, owner_tenant_id=None)

        resp = _resolve(
            "DELETE",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
        )

        assert resp["statusCode"] == 403 and _code(resp) == "BLOCK_004_IMMUTABLE"
        repo.delete_tenant_block.assert_not_called()


class TestUpdate:
    def _existing(self, **over):
        return _block(revision=2, **over)

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_renames_and_redescribes_keeping_contents(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = self._existing()
        repo.update_tenant_block.side_effect = lambda b, tenant_id, expected_revision: b

        resp = _resolve(
            "PATCH",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
            body={"name": "Align words", "description": "Renamed", "expectedRevision": 2},
        )

        assert resp["statusCode"] == 200, _body(resp)
        saved: Block = repo.update_tenant_block.call_args.args[0]
        assert (saved.name, saved.description) == ("Align words", "Renamed")
        assert [m.member_id for m in saved.members] == ["m1", "m2"]
        assert repo.update_tenant_block.call_args.kwargs == {
            "tenant_id": "tenant-a",
            "expected_revision": 2,
        }

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._nodes")
    @patch("nodes.api.routes.blocks._repo")
    def test_saving_over_replaces_members_rederives_and_drops_orphaned_presets(
        self, repo, nodes, ctx
    ):
        ctx.return_value = _ctx()
        nodes.get_version.side_effect = _catalog_with(
            ("align-words-submit", "1.0.0"), ("wait-for-async-job", "1.0.0")
        ).get_version
        repo.get_block.return_value = self._existing(
            presets=[
                {
                    "preset_id": "keeps",
                    "name": "Keeps",
                    "members": {"m1": {"configuration": {"x": 1}}},
                },
                {
                    "preset_id": "orphan",
                    "name": "Orphan",
                    "members": {"m2": {"configuration": {"x": 1}}},
                },
            ]
        )
        repo.update_tenant_block.side_effect = lambda b, tenant_id, expected_revision: b
        only_m1 = [_members()[0].model_dump(mode="json")] + [
            {**_members()[1].model_dump(mode="json"), "member_id": "m9"}
        ]

        resp = _resolve(
            "PATCH",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
            body={
                "members": only_m1,
                "edges": [
                    {"source": "m1", "source_handle": "job", "target": "m9", "target_handle": "job"}
                ],
            },
        )

        assert resp["statusCode"] == 200, _body(resp)
        saved: Block = repo.update_tenant_block.call_args.args[0]
        assert [m.member_id for m in saved.members] == ["m1", "m9"]
        assert saved.members[0].position == {"x": 0.0, "y": 0.0}  # re-based
        assert [p.preset_id for p in saved.presets] == ["keeps"]  # m2 is gone

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_a_stale_revision_is_409(self, repo, ctx):
        from nodes.api.routes.blocks import BlockConflictError

        ctx.return_value = _ctx()
        repo.get_block.return_value = self._existing()
        repo.update_tenant_block.side_effect = BlockConflictError("stale")
        resp = _resolve(
            "PATCH",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
            body={"name": "x", "expectedRevision": 1},
        )
        assert resp["statusCode"] == 409 and _code(resp) == "BLOCK_003_CONFLICT"

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_a_system_block_cannot_be_edited(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = _block(origin=BlockOrigin.SYSTEM, owner_tenant_id=None)
        resp = _resolve(
            "PATCH",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
            body={"name": "x"},
        )
        assert resp["statusCode"] == 403 and _code(resp) == "BLOCK_004_IMMUTABLE"
        repo.update_tenant_block.assert_not_called()

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_a_preset_carrying_wiring_is_refused(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = self._existing()
        resp = _resolve(
            "PATCH",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
            body={
                "presets": [
                    {
                        "preset_id": "bad",
                        "name": "Bad",
                        "members": {
                            "m1": {"configuration": {"source_words": "{{nodes.x.output.y}}"}}
                        },
                    }
                ]
            },
        )
        assert resp["statusCode"] in (400, 422)
        repo.update_tenant_block.assert_not_called()


class TestTheBrowserSpelling:
    """The canvas sends camelCase. Before the block models accepted it, a key
    like `memberId` was silently ignored and "Save as block" answered 400
    "members.0.member_id: Field required" on every attempt from the browser —
    while every test here, written in snake_case, passed."""

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._nodes")
    @patch("nodes.api.routes.blocks._repo")
    def test_save_accepts_camelcase(self, repo, nodes, ctx):
        ctx.return_value = _ctx()
        nodes.get_version.side_effect = _catalog_with(
            ("align-words-submit", "1.0.0"), ("wait-for-async-job", "1.0.0")
        ).get_version
        repo.create_tenant_block.side_effect = lambda b, tenant_id: b
        body = {
            "name": "Mine",
            "members": [
                {
                    "memberId": "a",
                    "nodeType": "align-words-submit",
                    "version": "1.0.0",
                    "alias": "align_submit",
                    "position": {"x": 0, "y": 0},
                    "configuration": {"source_words": "x"},
                    "faceOverrides": None,
                },
                {
                    "memberId": "b",
                    "nodeType": "wait-for-async-job",
                    "version": "1.0.0",
                    "alias": "wait_align",
                    "position": {"x": 300, "y": 0},
                    "configuration": {},
                },
            ],
            "edges": [{"source": "a", "sourceHandle": "job", "target": "b", "targetHandle": "job"}],
        }
        resp = _resolve("POST", "/nodes/blocks", body=body)
        assert resp["statusCode"] == 201, _body(resp)
        saved: Block = repo.create_tenant_block.call_args.args[0]
        assert [m.member_id for m in saved.members] == ["a", "b"]
        assert saved.edges[0].source_handle == "job"
        # Opaque configuration keeps its manifest keys verbatim.
        assert saved.members[0].configuration == {"source_words": "x"}

    @patch("nodes.api.routes.blocks.get_current_context")
    @patch("nodes.api.routes.blocks._repo")
    def test_update_reads_expected_revision_in_camelcase(self, repo, ctx):
        ctx.return_value = _ctx()
        repo.get_block.return_value = _block(revision=2)
        repo.update_tenant_block.side_effect = lambda b, tenant_id, expected_revision: b
        _resolve(
            "PATCH",
            "/nodes/blocks/async-align-abc12345",
            path_params={"block_id": "async-align-abc12345"},
            body={"name": "x", "expectedRevision": 2},
        )
        assert repo.update_tenant_block.call_args.kwargs["expected_revision"] == 2
