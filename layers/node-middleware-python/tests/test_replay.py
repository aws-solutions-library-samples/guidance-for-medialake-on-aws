"""Middleware execute-path replay.

Covers:

* ``build_step_identity`` — structural non-reusability (no replay block /
  no code digest / no verbatim checksum → None).
* ``compute_step_replay_key`` — byte-parity with the backend twin's key
  derivation (same canonical source), sensitivity matrix.
* ``defensive_recheck`` — fail-open on every error; invalidated /
  non-SUCCEEDED / dangling pointers are misses.
* Decorator wiring: a defensive-recheck hit short-circuits the user
  handler and returns ``status="reused"`` with same-shaped events
  (``NodeRunCompleted`` flagged ``reused=true`` + provenance); a miss
  executes normally and advances the pointer on success only; a failed
  handler never writes a pointer.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import pytest
from medialake_node_core.replay import (
    ReplayHit,
    StepReplayIdentity,
    build_step_identity,
    compute_step_replay_key,
    defensive_recheck,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

from .conftest import DATA_BUCKET, INSTANCE_ID, seed_input


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    """Pin ENVIRONMENT per-test (restored by pytest after each test).

    The replay identity REQUIRES ENVIRONMENT (no "dev" fallback — it
    partitions the ENV#{environment} pointer keyspace). The deploy worker
    injects it into node Lambdas; tests provide it via monkeypatch so the
    value never leaks into other test modules in the same pytest process.
    """
    monkeypatch.setenv("ENVIRONMENT", "test")


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def _identity(**overrides) -> StepReplayIdentity:
    base = dict(
        tenant_id="tenant-1",
        environment="prod",
        asset_id="asset-1",
        input_checksum="CRC64NVME:abc==",
        step_name="n_001",
        node_id="proxy-transcode",
        node_version="2.0.0",
        code_package_digest="sha256:code",
        resolved_config_digest="sha256:cfg",
        runtime="python3.13",
        handler_identity="handler.execute",
    )
    base.update(overrides)
    return StepReplayIdentity(**base)


class _CtxStub:
    tenant_id = "tenant-1"
    node_id = "proxy-transcode"
    instance_id = "n_001"
    version = "2.0.0"
    config: ClassVar[dict] = {"format": "mp4"}


class TestBuildStepIdentity:
    def test_no_replay_block_returns_none(self):
        assert build_step_identity(ctx=_CtxStub(), replay_block={}, inputs_data={}) is None

    def test_allow_reuse_false_returns_none(self):
        block = {"allow_reuse": False, "code_package_digest": "sha256:x"}
        assert build_step_identity(ctx=_CtxStub(), replay_block=block, inputs_data={}) is None

    def test_no_code_digest_returns_none(self):
        block = {"allow_reuse": True, "code_package_digest": ""}
        data = {"asset_id": "a1", "asset_checksum": "CRC64NVME:v"}
        assert build_step_identity(ctx=_CtxStub(), replay_block=block, inputs_data=data) is None

    def test_absent_checksum_returns_none(self):
        # Never decided against an absent checksum.
        block = {"allow_reuse": True, "code_package_digest": "sha256:x"}
        assert (
            build_step_identity(ctx=_CtxStub(), replay_block=block, inputs_data={"asset_id": "a1"})
            is None
        )

    def test_builds_identity_with_checksum_object(self):
        block = {
            "allow_reuse": True,
            "code_package_digest": "sha256:x",
            "runtime": "python3.13",
            "handler_identity": "handler.execute",
        }
        data = {
            "asset_id": "a1",
            "asset_checksum": {"algorithm": "CRC64NVME", "value": "zz=="},
        }
        identity = build_step_identity(ctx=_CtxStub(), replay_block=block, inputs_data=data)
        assert identity is not None
        assert identity.input_checksum == "CRC64NVME:zz=="
        assert identity.resolved_config_digest.startswith("sha256:")


class TestReplayKeyParity:
    def test_key_matches_backend_twin_derivation(self):
        # Recompute what backend domain.step_reuse.compute_identity_hash
        # produces for the same identity — both build the same canonical
        # source, so the keys must be byte-identical.
        from medialake_node_core.canonical_json import sha256_digest

        identity = _identity()
        step_digest = sha256_digest(
            {
                "stepName": "n_001",
                "nodeId": "proxy-transcode",
                "nodeVersion": "2.0.0",
                "runtime": "python3.13",
                "handlerIdentity": "handler.execute",
                "codePackageDigest": "sha256:code",
                "replaySchemaVersion": "1",
                "outputContractVersion": "1",
            }
        )
        expected = sha256_digest(
            {
                "tenantId": "tenant-1",
                "environmentId": "prod",
                "assetId": "asset-1",
                "assetChecksum": "CRC64NVME:abc==",
                "stepName": "n_001",
                "stepDigest": step_digest,
                "resolvedStepConfigDigest": "sha256:cfg",
                "declaredInputSetDigest": "",
                "allowReuse": True,
            }
        )
        assert compute_step_replay_key(identity) == expected

    def test_key_sensitivity(self):
        baseline = compute_step_replay_key(_identity())
        for field, value in [
            ("tenant_id", "tenant-2"),
            ("environment", "dev"),
            ("asset_id", "asset-2"),
            ("input_checksum", "CRC64NVME:other"),
            ("code_package_digest", "sha256:other"),
            ("resolved_config_digest", "sha256:other"),
            ("node_version", "3.0.0"),
        ]:
            assert compute_step_replay_key(_identity(**{field: value})) != baseline, field


class TestDefensiveRecheck:
    def test_no_table_env_fails_open(self, monkeypatch):
        monkeypatch.delenv("EXECUTIONS_TABLE", raising=False)
        import medialake_node_core.replay as replay_module

        monkeypatch.setattr(replay_module, "_dynamodb_table", None)
        assert defensive_recheck(_identity()) is None

    def test_table_error_fails_open(self, monkeypatch):
        import medialake_node_core.replay as replay_module

        table = MagicMock()
        table.get_item.side_effect = RuntimeError("DDB down")
        monkeypatch.setattr(replay_module, "_dynamodb_table", table)
        assert defensive_recheck(_identity()) is None

    def _table_with_item(self, item, monkeypatch):
        import medialake_node_core.replay as replay_module

        table = MagicMock()
        table.get_item.return_value = {"Item": item} if item else {}
        monkeypatch.setattr(replay_module, "_dynamodb_table", table)
        return table

    def test_invalidated_pointer_is_miss(self, monkeypatch):
        self._table_with_item(
            {
                "invalidated": True,
                "status": "SUCCEEDED",
                "latestSuccessfulStepManifestUri": "s3://b/m.json",
            },
            monkeypatch,
        )
        assert defensive_recheck(_identity()) is None

    def test_non_succeeded_pointer_is_miss(self, monkeypatch):
        self._table_with_item(
            {
                "invalidated": False,
                "status": "FAILED",
                "latestSuccessfulStepManifestUri": "s3://b/m.json",
            },
            monkeypatch,
        )
        assert defensive_recheck(_identity()) is None

    def test_dangling_manifest_is_miss(self, monkeypatch):
        self._table_with_item(
            {
                "invalidated": False,
                "status": "SUCCEEDED",
                "latestSuccessfulStepManifestUri": "s3://b/gone.json",
            },
            monkeypatch,
        )
        broken_s3 = MagicMock()
        broken_s3.get_object.side_effect = RuntimeError("404")
        assert defensive_recheck(_identity(), s3_client=broken_s3) is None

    def test_sound_pointer_is_hit_with_references(self, monkeypatch):
        self._table_with_item(
            {
                "invalidated": False,
                "status": "SUCCEEDED",
                "latestSuccessfulStepManifestUri": "s3://b/steps/n_001/step-manifest.json",
                "latestSuccessfulExecutionId": "exec-0",
                "node_run_id": "run-0",
            },
            monkeypatch,
        )
        manifest = {
            "data": {"proxy": "ready"},
            "artifacts": {"proxy_video": {"s3Uri": "s3://content/rep/proxy.mp4"}},
        }
        s3 = MagicMock()
        s3.get_object.return_value = {"Body": MagicMock(read=lambda: json.dumps(manifest).encode())}
        hit = defensive_recheck(_identity(), s3_client=s3)
        assert isinstance(hit, ReplayHit)
        assert hit.execution_id == "exec-0"
        assert hit.artifacts == {"proxy_video": "s3://content/rep/proxy.mp4"}
        assert hit.data == {"proxy": "ready"}


# ---------------------------------------------------------------------------
# Decorator wiring (moto-backed S3)
# ---------------------------------------------------------------------------


def _replay_event(base_event: dict[str, Any], payload_uri: str) -> dict[str, Any]:
    event = dict(base_event)
    event["payload_uri"] = payload_uri
    event["replay"] = {
        "allow_reuse": True,
        "code_package_digest": "sha256:code",
        "runtime": "python3.13",
        "handler_identity": "handler.execute",
    }
    return event


@pytest.fixture()
def _patched_s3(s3_client, monkeypatch):
    """Route the middleware's boto3 S3 usage through the moto client."""
    import boto3

    real_client = boto3.client

    def fake_client(service, *args, **kwargs):
        if service == "s3":
            return s3_client
        return real_client(service, *args, **kwargs)

    monkeypatch.setattr(boto3, "client", fake_client)
    return s3_client


class TestDecoratorReplayPath:
    def test_hit_short_circuits_handler(self, _patched_s3, base_event, lambda_context, monkeypatch):
        payload_uri = seed_input(
            _patched_s3,
            data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="},
        )
        event = _replay_event(base_event, payload_uri)

        hit = ReplayHit(
            step_manifest_uri="s3://b/hist/step-manifest.json",
            execution_id="exec-0",
            node_run_id="run-0",
            artifacts={"out": "s3://content/rep/out.mp4"},
            data={"answer": 42},
        )
        called = []

        @node_handler
        def handler(ctx, inputs):
            called.append(True)
            return {"never": "runs"}

        published: list[Any] = []
        with (
            patch("medialake_node_core.replay.defensive_recheck", return_value=hit),
            patch(
                "node_middleware.decorator._publish_lineage_event",
                side_effect=lambda _ctx, ev: published.append(ev),
            ),
        ):
            result = handler(event, lambda_context)

        assert called == []  # business logic never ran
        assert result["status"] == "reused"
        assert result["reused"] is True
        assert result["reused_from_execution_id"] == "exec-0"

        # output.json written in reference form (decision E).
        prefix = base_event["context"]["execution_prefix"]
        key = f"{prefix}nodes/{INSTANCE_ID}/output.json"
        body = json.loads(_patched_s3.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read())
        assert body["reused"] is True
        assert body["artifacts"] == {"out": "s3://content/rep/out.mp4"}
        assert body["reused_from_step_manifest_uri"] == "s3://b/hist/step-manifest.json"

        # Same-shaped NodeRunCompleted flagged reused=true with provenance.
        completed = [e for e in published if type(e).__name__ == "NodeRunCompleted"]
        assert len(completed) == 1
        detail = completed[0].to_detail()
        assert detail["status"] == "succeeded"
        assert detail["reused"] is True
        assert detail["replay_decision"] == "STEP_REUSED"
        assert detail["side_effects_suppression_recommended"] is True
        assert detail["reused_from_execution_id"] == "exec-0"
        assert detail["reused_from_node_run_id"] == "run-0"
        # The reuse decision moment is recorded exactly, and
        # shares one clock read with completion + effects recording.
        assert detail["reused_at"] == detail["completed_at"]
        assert detail["step_effects_recorded_at"] == detail["completed_at"]
        # Same identity fields as an executed completion (same shape).
        for field in ("tenant_id", "node_run_id", "pipeline_run_id", "node_id", "completed_at"):
            assert field in detail

    def test_miss_executes_and_advances_pointer(self, _patched_s3, base_event, lambda_context):
        payload_uri = seed_input(
            _patched_s3,
            data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="},
        )
        event = _replay_event(base_event, payload_uri)
        advanced: list[dict] = []

        @node_handler
        def handler(ctx, inputs):
            return {"transcoded": True}

        with (
            patch("medialake_node_core.replay.defensive_recheck", return_value=None),
            patch(
                "medialake_node_core.replay.advance_replay_pointer",
                side_effect=lambda **kw: advanced.append(kw) or True,
            ),
        ):
            result = handler(event, lambda_context)

        assert result["status"] == "completed"
        assert len(advanced) == 1
        assert advanced[0]["manifest_uri"].endswith("step-manifest.json")

    def test_failed_handler_never_advances_pointer(self, _patched_s3, base_event, lambda_context):
        payload_uri = seed_input(
            _patched_s3,
            data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="},
        )
        event = _replay_event(base_event, payload_uri)
        advanced: list[dict] = []

        @node_handler
        def handler(ctx, inputs):
            raise ValueError("boom")

        with (
            patch("medialake_node_core.replay.defensive_recheck", return_value=None),
            patch(
                "medialake_node_core.replay.advance_replay_pointer",
                side_effect=lambda **kw: advanced.append(kw) or True,
            ),
            pytest.raises(Exception),
        ):
            handler(event, lambda_context)

        assert advanced == []  # Failed steps never write pointers

    def test_failed_handler_still_writes_a_step_manifest(
        self, _patched_s3, base_event, lambda_context
    ):
        """A failed step records the SAME document shape a success does.

        Writing a manifest is not the same as advancing the pointer: readers get
        one shape for every step, while reuse eligibility stays success-only.
        """
        payload_uri = seed_input(
            _patched_s3,
            data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="},
        )
        event = _replay_event(base_event, payload_uri)
        written: list[dict] = []

        @node_handler
        def handler(ctx, inputs):
            raise ValueError("boom")

        with (
            patch("medialake_node_core.replay.defensive_recheck", return_value=None),
            patch(
                "medialake_node_core.replay.advance_replay_pointer",
                return_value=True,
            ),
            patch(
                "medialake_node_core.replay.write_step_manifest",
                side_effect=lambda **kw: (
                    written.append(kw) or "s3://b/steps/inst-001/step-manifest.json"
                ),
            ),
            pytest.raises(Exception),
        ):
            handler(event, lambda_context)

        assert len(written) == 1
        assert written[0]["status"] == "FAILED"
        assert written[0]["error_uri"].endswith("error.json")

    def test_a_map_prepare_phase_is_never_reused(self, _patched_s3, base_event, lambda_context):
        """A reused prepare answered without its map control block (a dev environment, n_map_vad)."""
        payload_uri = seed_input(
            _patched_s3, data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="}
        )
        event = _replay_event(base_event, payload_uri)
        event["phase"] = "prepare"
        hit = ReplayHit(
            step_manifest_uri="s3://b/hist/step-manifest.json",
            execution_id="exec-0",
            node_run_id="run-0",
            artifacts={},
            data={"chunk_count": 8},
        )
        recheck_calls: list[Any] = []

        @node_handler
        def handler(ctx, inputs):
            return NodeOutput(
                data={"chunk_count": 1},
                map_control={
                    "chunk_indexes": [0],
                    "chunk_count": 1,
                    "map_run_id": "run-1",
                    "manifest_uri": "s3://b/m.json",
                },
            )

        def recheck(*_a, **_k):
            recheck_calls.append(1)
            return hit

        with patch("medialake_node_core.replay.defensive_recheck", side_effect=recheck):
            result = handler(event, lambda_context)

        assert recheck_calls == []
        assert result["status"] == "completed"
        assert result["chunk_indexes"] == [0]

    def test_no_replay_block_is_plain_execution(self, _patched_s3, base_event, lambda_context):
        payload_uri = seed_input(_patched_s3)
        event = dict(base_event)
        event["payload_uri"] = payload_uri
        recheck_calls: list[Any] = []

        @node_handler
        def handler(ctx, inputs):
            return {"ok": True}

        with patch(
            "medialake_node_core.replay.defensive_recheck",
            side_effect=lambda *a, **k: recheck_calls.append(1),
        ):
            result = handler(event, lambda_context)

        assert result["status"] == "completed"
        assert recheck_calls == []  # allow_reuse=false → never checked

    def test_recheck_crash_fails_open_to_execution(self, _patched_s3, base_event, lambda_context):
        payload_uri = seed_input(
            _patched_s3,
            data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="},
        )
        event = _replay_event(base_event, payload_uri)

        @node_handler
        def handler(ctx, inputs):
            return {"executed": True}

        with patch(
            "medialake_node_core.replay.defensive_recheck",
            side_effect=RuntimeError("recheck exploded"),
        ):
            result = handler(event, lambda_context)

        assert result["status"] == "completed"  # decision C — fail open


# ---------------------------------------------------------------------------
# Prompt/model lineage survives a replayed step
# ---------------------------------------------------------------------------

_LINEAGE = [{"prompt_id": "p", "prompt_version": 3, "invocation_id": "inv-0", "hops": 0}]


class TestReplayLineage:
    def test_hit_carries_the_manifest_lineage(self, monkeypatch):
        TestDefensiveRecheck._table_with_item(
            None,
            {
                "invalidated": False,
                "status": "SUCCEEDED",
                "latestSuccessfulStepManifestUri": "s3://b/steps/n_001/step-manifest.json",
                "latestSuccessfulExecutionId": "exec-0",
                "node_run_id": "run-0",
            },
            monkeypatch,
        )
        manifest = {
            "data": {},
            "artifacts": {},
            "generation": _LINEAGE,
            "generationTruncated": True,
        }
        s3 = MagicMock()
        s3.get_object.return_value = {"Body": MagicMock(read=lambda: json.dumps(manifest).encode())}
        hit = defensive_recheck(_identity(), s3_client=s3)
        assert hit.generation == _LINEAGE
        assert hit.generation_truncated is True

    def test_reused_envelope_restores_the_original_lineage(
        self, _patched_s3, base_event, lambda_context, execution_prefix
    ):
        payload_uri = seed_input(
            _patched_s3, data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="}
        )
        hit = ReplayHit(
            step_manifest_uri="s3://b/hist/step-manifest.json",
            execution_id="exec-0",
            node_run_id="run-0",
            artifacts={},
            data={"answer": 42},
            generation=_LINEAGE,
        )

        @node_handler
        def handler(ctx, inputs):
            return {"never": "runs"}

        with (
            patch("medialake_node_core.replay.defensive_recheck", return_value=hit),
            patch("node_middleware.decorator._publish_lineage_event"),
        ):
            result = handler(_replay_event(base_event, payload_uri), lambda_context)
        assert result["status"] == "reused"
        from .conftest import DATA_BUCKET, INSTANCE_ID

        body = _patched_s3.get_object(
            Bucket=DATA_BUCKET, Key=f"{execution_prefix}nodes/{INSTANCE_ID}/output.json"
        )["Body"].read()
        assert json.loads(body)["generation"] == _LINEAGE

    def test_executed_step_records_its_lineage_on_the_manifest(
        self, _patched_s3, base_event, lambda_context
    ):
        payload_uri = seed_input(
            _patched_s3, data={"asset_id": "a1", "asset_checksum": "CRC64NVME:v=="}
        )
        captured: dict[str, Any] = {}

        @node_handler
        def handler(ctx, inputs):
            ctx.record_model_invocation(
                prompt_id="p", prompt_version=3, invocation_id="inv-9", model_id="m"
            )
            return {"ok": True}

        def spy(**kwargs):
            captured.update(kwargs)
            return "s3://b/m.json"

        with (
            patch("medialake_node_core.replay.defensive_recheck", return_value=None),
            patch("medialake_node_core.replay.write_step_manifest", side_effect=spy),
            patch("medialake_node_core.replay.advance_replay_pointer"),
            patch("node_middleware.decorator._publish_lineage_event"),
        ):
            handler(_replay_event(base_event, payload_uri), lambda_context)
        [record] = captured["generation"]
        assert record["prompt"]["id"] == "p" and record["invocationId"] == "inv-9"
        assert record["hops"] == 0


# ---------------------------------------------------------------------------
# Cross-runtime golden identities (contracts/replay/step-identity-vectors.json)
# ---------------------------------------------------------------------------


class TestGoldenStepIdentities:
    """The JS middleware asserts against the same file. These vectors were
    generated from THIS implementation; if one fails, the replay key changed and
    every pointer written under the old key is orphaned — a contract change, not
    a test to update."""

    @staticmethod
    def _vectors() -> list[dict[str, Any]]:
        import json as _json
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[3]
            / "contracts"
            / "replay"
            / "step-identity-vectors.json"
        )
        return _json.loads(path.read_text(encoding="utf-8"))["vectors"]

    def test_there_are_vectors(self) -> None:
        assert len(self._vectors()) == 14

    @pytest.mark.parametrize("index", range(14))
    def test_vector(self, index: int, monkeypatch: pytest.MonkeyPatch) -> None:
        from types import SimpleNamespace

        from medialake_node_core.replay import build_step_identity, compute_step_replay_key

        vector = self._vectors()[index]
        monkeypatch.setenv("ENVIRONMENT", vector["environment"])
        ctx = SimpleNamespace(
            **vector["ctx"],
            config=vector["config"],
            secret_redactions=vector["secret_redactions"],
            subject_inputs=vector.get("subject_inputs", []),
        )
        subject = SimpleNamespace(**vector["subject"]) if vector.get("subject") else None
        identity = build_step_identity(
            ctx=ctx,
            replay_block=vector["replay"],
            inputs_data=vector["inputs"],
            extra_inputs=vector.get("extra_inputs"),
            subject=subject,
        )
        expected = vector["expected"]
        if expected is None:
            assert identity is None
            return
        assert identity is not None
        assert identity.resolved_config_digest == expected["resolvedConfigDigest"]
        assert identity.input_checksum == expected["inputChecksum"]
        assert identity.declared_input_set_digest == expected["declaredInputSetDigest"]
        assert compute_step_replay_key(identity) == expected["stepReplayKey"]


class TestReuseFailsOpen:
    def test_failed_reuse_output_write_executes_instead(
        self, _patched_s3, base_event, lambda_context, monkeypatch
    ) -> None:
        """A reuse whose output.json write fails must execute, not raise a raw error."""
        from botocore.exceptions import ClientError
        from medialake_node_core.replay import ReplayHit
        from medialake_node_core.s3_helpers import S3Helpers

        monkeypatch.setenv("ENVIRONMENT", "dev")
        seed_input(_patched_s3)
        hit = ReplayHit(
            step_manifest_uri="s3://b/m.json",
            execution_id="e0",
            node_run_id="r0",
            artifacts={},
            data={"a": 1},
        )
        real_put = S3Helpers.put_json
        calls = {"n": 0}

        def flaky_put(self: Any, uri: str, data: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 1 and uri.endswith("/output.json"):
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "PutObject")
            real_put(self, uri, data)

        ran: list[int] = []

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ran.append(1)
            return {"fresh": True}

        with (
            patch("medialake_node_core.replay.build_step_identity", return_value=object()),
            patch("medialake_node_core.replay.defensive_recheck", return_value=hit),
            patch("medialake_node_core.replay.write_step_manifest", return_value="s3://b/sm.json"),
            patch("medialake_node_core.replay.advance_replay_pointer", return_value=True),
            patch.object(S3Helpers, "put_json", flaky_put),
        ):
            result = execute({**base_event, "replay": {"allow_reuse": True}}, lambda_context)
        assert ran == [1]
        assert result["status"] == "completed"


# ---------------------------------------------------------------------------
# The subject anchors the identity (the protocol pipelines actually run on)
# ---------------------------------------------------------------------------


class _MemoryTable:
    """GetItem/UpdateItem over a dict, enough for the pointer read + advance."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}

    def get_item(self, Key):  # noqa: N803 — boto3 spelling
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": dict(item)} if item else {}

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues, **kwargs):  # noqa: N803
        item = self.items.setdefault((Key["PK"], Key["SK"]), {"PK": Key["PK"], "SK": Key["SK"]})
        names = kwargs.get("ExpressionAttributeNames", {})
        for assignment in UpdateExpression.removeprefix("SET ").split(","):
            name, _, value = (part.strip() for part in assignment.partition("="))
            item[names.get(name, name)] = ExpressionAttributeValues[value]


class TestSubjectAnchoredReuse:
    """Pipelines hand a step the trigger envelope (``assetId``, no checksum). The
    identity is anchored on the run's subject instead: its asset id and the content
    hash of the representation it resolved."""

    @staticmethod
    def _run(s3_client, base_event, lambda_context, *, data, monkeypatch, table):
        from types import SimpleNamespace

        from medialake_node_core import replay as replay_module

        monkeypatch.setattr(replay_module, "_dynamodb_table", table)
        payload_uri = seed_input(s3_client, data=data)
        event = _replay_event(base_event, payload_uri)
        event["context"] = {**event["context"], "subject_assets": ["a-subject"]}
        subject = SimpleNamespace(asset_id="a-subject", content_hash="txAozkWpcmk=")
        calls: list[int] = []

        @node_handler
        def handler(ctx, inputs):
            calls.append(1)
            return {"windows": [1, 2, 3]}

        with (
            patch("node_middleware.decorator._replay_anchor_subject", return_value=subject),
            patch("node_middleware.decorator._publish_lineage_event"),
        ):
            result = handler(event, lambda_context)
        return result, calls

    def test_second_run_on_the_same_subject_is_reused(
        self, _patched_s3, base_event, lambda_context, monkeypatch
    ):
        table = _MemoryTable()
        envelope = {"schema": "trigger-output/2", "assetId": "a-subject"}
        first, ran1 = self._run(
            _patched_s3,
            base_event,
            lambda_context,
            data=envelope,
            monkeypatch=monkeypatch,
            table=table,
        )
        assert (first["status"], ran1) == ("completed", [1])
        [(pk, sk)] = table.items
        assert pk == "TENANT#tenant-abc#ENV#test#ASSET#a-subject"
        assert table.items[(pk, sk)]["assetChecksum"] == "contentHash:txAozkWpcmk="

        second, ran2 = self._run(
            _patched_s3,
            base_event,
            lambda_context,
            data=envelope,
            monkeypatch=monkeypatch,
            table=table,
        )
        assert (second["status"], ran2) == ("reused", [])

    def test_different_upstream_data_is_a_different_step(
        self, _patched_s3, base_event, lambda_context, monkeypatch
    ):
        """Same subject, same config, different input data: NOT the same work."""
        table = _MemoryTable()
        self._run(
            _patched_s3,
            base_event,
            lambda_context,
            data={"duration_seconds": 60},
            monkeypatch=monkeypatch,
            table=table,
        )
        second, ran = self._run(
            _patched_s3,
            base_event,
            lambda_context,
            data={"duration_seconds": 90},
            monkeypatch=monkeypatch,
            table=table,
        )
        assert (second["status"], ran) == ("completed", [1])
        assert len(table.items) == 2

    def test_no_anchor_executes(self, _patched_s3, base_event, lambda_context):
        payload_uri = seed_input(_patched_s3, data={"assetId": "a"})
        event = _replay_event(base_event, payload_uri)

        @node_handler
        def handler(ctx, inputs):
            return {"ok": True}

        with patch("node_middleware.decorator._replay_anchor_subject", return_value=None):
            result = handler(event, lambda_context)
        assert result["status"] == "completed"

    def test_unreachable_table_executes_and_warns(
        self, _patched_s3, base_event, lambda_context, monkeypatch, caplog
    ):
        """The Stage 3b gap: this used to fail open with only a debug line."""
        import logging
        from types import SimpleNamespace

        from medialake_node_core import replay as replay_module

        broken = MagicMock()
        broken.get_item.side_effect = RuntimeError("ResourceNotFoundException")
        monkeypatch.setattr(replay_module, "_dynamodb_table", broken)
        payload_uri = seed_input(_patched_s3, data={"x": 1})
        event = _replay_event(base_event, payload_uri)

        @node_handler
        def handler(ctx, inputs):
            return {"ok": True}

        subject = SimpleNamespace(asset_id="a", content_hash="h")
        with (
            caplog.at_level(logging.WARNING, logger="node_middleware.replay"),
            patch("node_middleware.decorator._replay_anchor_subject", return_value=subject),
        ):
            result = handler(event, lambda_context)
        assert result["status"] == "completed"
        assert any(
            r.levelno == logging.WARNING and "Step replay lookup failed" in r.getMessage()
            for r in caplog.records
        )
