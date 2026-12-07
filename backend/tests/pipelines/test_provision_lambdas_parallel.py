"""Unit tests for the Tier 2 parallel Lambda provisioning coordinator.

Covers:
    * ``ThreadPoolExecutor(max_workers=10)`` caps
      in-flight Lambda API calls.
    * ``TooManyRequestsException`` retry with
      exponential backoff ``1.5 ** attempt``.
    * S3 ``HeadObject`` pre-flight before
      dispatching any worker; missing artifacts surface as
      ``PIPE_PROVISION_ARTIFACT_MISSING``.
    * A failure aborts further submissions but
      lets in-flight futures settle so successful creates can still be
      registered with the :class:`ResourceTracker` for rollback.
    * Unchanged Lambdas copy ARNs with zero
      AWS calls.
"""

from __future__ import annotations

import threading
import time
from typing import Any
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from domain.incremental import ResourceDiff
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from infra.resource_tracker import ResourceTracker
from workers.deploy_pipeline._provision_lambdas_parallel import (
    DeployError,
    _create_lambda_with_retry,
    _head_object_preflight,
    provision_lambdas_parallel,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _node(instance_id: str, alias: str, node_type: str = "send-email") -> NodeConfig:
    """Build a minimal non-trigger NodeConfig for coordinator tests."""
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def _throttle_error() -> ClientError:
    """Build a ``TooManyRequestsException`` ClientError."""
    return ClientError(
        error_response={
            "Error": {"Code": "TooManyRequestsException", "Message": "Slow down"},
            "ResponseMetadata": {"HTTPStatusCode": 429},
        },
        operation_name="CreateFunction",
    )


def _missing_object_error() -> ClientError:
    """Build a 404 ClientError for HeadObject."""
    return ClientError(
        error_response={
            "Error": {"Code": "404", "Message": "Not Found"},
            "ResponseMetadata": {"HTTPStatusCode": 404},
        },
        operation_name="HeadObject",
    )


def _default_artifact_resolver(node_type: str) -> tuple[str, str]:
    return (f"s3://bucket/{node_type}/handler.zip", f"sha_{node_type}")


class _FakeS3Client:
    """Minimal S3 client stub whose ``head_object`` always succeeds."""

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"ContentLength": 1024}


class _MissingS3Client:
    """S3 client stub that always 404s on ``head_object``."""

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        raise _missing_object_error()


class _ProvisionerSpy:
    """Lightweight in-memory provisioner substitute.

    Keeps call counts and optionally delays / throws to simulate
    throttling, failures, and bounded parallelism.
    """

    def __init__(
        self,
        *,
        s3_client: Any = None,
        create_delay: float = 0.0,
        create_error_on_instance_id: str | None = None,
        create_throttles: dict[str, int] | None = None,
    ) -> None:
        self._s3 = s3_client or _FakeS3Client()
        self._create_delay = create_delay
        self._create_error_on = create_error_on_instance_id
        self._create_throttles = dict(create_throttles or {})

        # Bookkeeping
        self.created: list[NodeConfig] = []
        self.updated_code: list[NodeConfig] = []
        self.updated_config: list[NodeConfig] = []
        self.deleted_arns: list[str] = []
        # Last create_node_lambda keyword args — set on each successful create.
        self.last_runtime: str = "python3.13"
        self.last_layer_arns: list[str] | None = None
        self.last_extra_env: dict[str, str] | None = None
        self.last_memory_mb: int | None = None
        self.last_timeout_s: int | None = None
        self.last_packaging: str = "zip"
        self.last_image_uri: str | None = None
        self.last_recreate_on_conflict: bool = False
        self.inflight_counter = 0
        self.max_inflight = 0
        self._inflight_lock = threading.Lock()

    def _track_inflight(self) -> None:
        with self._inflight_lock:
            self.inflight_counter += 1
            if self.inflight_counter > self.max_inflight:
                self.max_inflight = self.inflight_counter

    def _release_inflight(self) -> None:
        with self._inflight_lock:
            self.inflight_counter -= 1

    def create_node_lambda(
        self,
        pipeline_id: str,
        node: NodeConfig,
        role_arn: str,
        s3_uri: str,
        *,
        runtime: str = "python3.13",
        handler: str | None = None,
        architecture: str | None = None,
        layer_arns: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        packaging: str = "zip",
        image_uri: str | None = None,
        memory_mb: int | None = None,
        timeout_s: int | None = None,
        ephemeral_storage_mb: int | None = None,
        recreate_on_conflict: bool = False,
    ) -> str:
        self._track_inflight()
        try:
            if self._create_delay:
                time.sleep(self._create_delay)
            # Simulate throttles — decrement counter each attempt, throw
            # until depleted.
            throttles_left = self._create_throttles.get(node.instance_id, 0)
            if throttles_left > 0:
                self._create_throttles[node.instance_id] = throttles_left - 1
                raise _throttle_error()
            if self._create_error_on and self._create_error_on == node.instance_id:
                raise RuntimeError(f"synthetic failure for {node.instance_id}")
            self.created.append(node)
            # Track what runtime/layers/env were requested for assertion in tests.
            self.last_runtime = runtime
            self.last_layer_arns = layer_arns
            self.last_extra_env = extra_env
            self.last_memory_mb = memory_mb
            self.last_timeout_s = timeout_s
            self.last_packaging = packaging
            self.last_image_uri = image_uri
            self.last_recreate_on_conflict = recreate_on_conflict
            return f"arn:aws:lambda:us-east-1:123456789012:function:pipe-{pipeline_id[:8]}-{node.alias}"
        finally:
            self._release_inflight()

    def update_lambda_code(
        self,
        pipeline_id: str,
        node: NodeConfig,
        s3_uri: str,
    ) -> str:
        self.updated_code.append(node)
        return f"arn:aws:lambda:us-east-1:123456789012:function:pipe-{pipeline_id[:8]}-{node.alias}"

    def update_lambda_configuration(
        self,
        pipeline_id: str,
        node: NodeConfig,
        environment: dict[str, str] | None = None,
        memory_size: int | None = None,
        timeout: int | None = None,
    ) -> str:
        self.updated_config.append(node)
        return f"arn:aws:lambda:us-east-1:123456789012:function:pipe-{pipeline_id[:8]}-{node.alias}"

    def _delete_lambda(self, arn: str) -> None:  # noqa: SLF001
        self.deleted_arns.append(arn)


# ---------------------------------------------------------------------------
# Retry helper
# ---------------------------------------------------------------------------


class TestCreateLambdaWithRetry:
    """Unit tests for ``_create_lambda_with_retry``."""

    def test_succeeds_on_first_attempt(self) -> None:
        attempts: list[int] = []

        def fn() -> str:
            attempts.append(1)
            return "arn:x"

        assert _create_lambda_with_retry(fn, attempts=3) == "arn:x"
        assert len(attempts) == 1

    def test_retries_on_throttle_and_succeeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two throttles, then success."""
        # Neutralise the sleep so the test is fast.
        monkeypatch.setattr(time, "sleep", lambda _s: None)

        call_count = {"value": 0}

        def fn() -> str:
            call_count["value"] += 1
            if call_count["value"] <= 2:
                raise _throttle_error()
            return "arn:x"

        assert _create_lambda_with_retry(fn, attempts=3) == "arn:x"
        assert call_count["value"] == 3

    def test_exhausts_attempts_on_persistent_throttle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(time, "sleep", lambda _s: None)

        def fn() -> str:
            raise _throttle_error()

        with pytest.raises(ClientError) as excinfo:
            _create_lambda_with_retry(fn, attempts=3)

        assert excinfo.value.response["Error"]["Code"] == "TooManyRequestsException"

    def test_non_throttle_error_re_raises_immediately(self) -> None:
        """Non-throttle ClientErrors skip retries and propagate."""
        call_count = {"value": 0}

        def fn() -> str:
            call_count["value"] += 1
            raise ClientError(
                error_response={"Error": {"Code": "ValidationException", "Message": "bad"}},
                operation_name="CreateFunction",
            )

        with pytest.raises(ClientError):
            _create_lambda_with_retry(fn, attempts=5)
        assert call_count["value"] == 1

    def test_backoff_sleeps_are_called_in_sequence(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verify the ``1.5 ** attempt`` schedule is applied between attempts."""
        sleeps: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

        call_count = {"value": 0}

        def fn() -> str:
            call_count["value"] += 1
            if call_count["value"] < 3:
                raise _throttle_error()
            return "arn:x"

        _create_lambda_with_retry(fn, attempts=3)
        # Two sleeps between three attempts; no sleep after the final success.
        assert sleeps == [1.0, 1.5]

    def test_role_propagation_floor_escalates_per_attempt(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """IAM propagation retries sleep 10s, 20s, 30s… — not the fast throttle
        schedule. A flat 5s floor gave ~10s of budget at the default 3
        attempts, which 2 of 9 pipelines exceeded during the first-deploy
        hydration burst (observed live: permanently failed office/blender)."""
        sleeps: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
        call_count = {"value": 0}

        def fn() -> str:
            call_count["value"] += 1
            if call_count["value"] < 4:
                raise ClientError(
                    error_response={
                        "Error": {
                            "Code": "InvalidParameterValueException",
                            "Message": (
                                "The role defined for the function cannot be assumed by Lambda."
                            ),
                        }
                    },
                    operation_name="CreateFunction",
                )
            return "arn:x"

        _create_lambda_with_retry(fn, attempts=4)
        assert sleeps == [10.0, 20.0, 30.0]

    def test_zero_jitter_matches_exact_schedule(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """jitter_ratio=0 (the default) leaves the deterministic schedule intact."""
        sleeps: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

        call_count = {"value": 0}

        def fn() -> str:
            call_count["value"] += 1
            if call_count["value"] < 3:
                raise _throttle_error()
            return "arn:x"

        _create_lambda_with_retry(fn, attempts=3, jitter_ratio=0.0)
        assert sleeps == [1.0, 1.5]

    def test_jitter_ratio_adds_bounded_multiplicative_delay(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With jitter_ratio>0 each backoff is scaled by ``1 + U(0, ratio)``.

        Decorrelates concurrent workers so a shared throttle instant does not
        produce a synchronized retry that immediately re-throttles.
        """
        import workers.deploy_pipeline._provision_lambdas_parallel as prov_mod

        sleeps: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
        # Pin the jitter draw to its maximum so the schedule is deterministic.
        monkeypatch.setattr(prov_mod.random, "uniform", lambda _lo, hi: hi)

        call_count = {"value": 0}

        def fn() -> str:
            call_count["value"] += 1
            if call_count["value"] < 3:
                raise _throttle_error()
            return "arn:x"

        _create_lambda_with_retry(fn, attempts=3, jitter_ratio=0.5)
        # Base schedule [1.0, 1.5] each scaled by (1 + 0.5).
        assert sleeps == [1.5, 2.25]


# ---------------------------------------------------------------------------
# HeadObject pre-flight
# ---------------------------------------------------------------------------


class TestHeadObjectPreflight:
    """Unit tests for ``_head_object_preflight``."""

    def test_success_is_silent(self) -> None:
        client = _FakeS3Client()
        _head_object_preflight(client, "s3://bucket/key.zip")

    def test_404_raises_missing_artifact(self) -> None:
        with pytest.raises(DeployError) as excinfo:
            _head_object_preflight(_MissingS3Client(), "s3://bucket/missing.zip")
        assert excinfo.value.code == "PIPE_PROVISION_ARTIFACT_MISSING"
        assert "s3://bucket/missing.zip" in excinfo.value.message
        assert excinfo.value.stage == "tier2_preflight"

    def test_access_denied_surfaces_as_generic_deploy_error(self) -> None:
        class _AccessDenied:
            def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
                raise ClientError(
                    error_response={
                        "Error": {"Code": "AccessDenied", "Message": "nope"},
                        "ResponseMetadata": {"HTTPStatusCode": 403},
                    },
                    operation_name="HeadObject",
                )

        with pytest.raises(DeployError) as excinfo:
            _head_object_preflight(_AccessDenied(), "s3://bucket/locked.zip")
        assert excinfo.value.code == "PIPE_PROVISION_GENERIC"

    def test_malformed_uri_raises_generic(self) -> None:
        with pytest.raises(DeployError) as excinfo:
            _head_object_preflight(_FakeS3Client(), "not-an-s3-uri")
        assert excinfo.value.code == "PIPE_PROVISION_GENERIC"


# ---------------------------------------------------------------------------
# Coordinator — unchanged-only path
# ---------------------------------------------------------------------------


class TestUnchangedPath:
    """**R4.8** — Unchanged Lambdas copy ARNs without any AWS calls."""

    def test_unchanged_only_returns_copies_without_api_calls(self) -> None:
        nodes = [_node("i-1", "email"), _node("i-2", "thumb")]
        diff = ResourceDiff(
            lambdas_unchanged={"i-1": "arn:a", "i-2": "arn:b"},
        )
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=nodes,
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
        )

        assert result == {"email": "arn:a", "thumb": "arn:b"}
        assert provisioner.created == []
        assert provisioner.updated_code == []
        assert provisioner.updated_config == []
        assert tracker.count == 0


# ---------------------------------------------------------------------------
# Coordinator — pre-flight
# ---------------------------------------------------------------------------


class TestPreflight:
    """**R4.4** — S3 HeadObject pre-flight runs before any worker."""

    def test_missing_artifact_fails_before_create(self) -> None:
        node = _node("i-1", "email")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy(s3_client=_MissingS3Client())
        tracker = ResourceTracker()

        with pytest.raises(DeployError) as excinfo:
            provision_lambdas_parallel(
                diff=diff,
                nodes=[node],
                role_arn="arn:aws:iam::123:role/r",
                provisioner=provisioner,  # type: ignore[arg-type]
                artifact_resolver=_default_artifact_resolver,
                tracker=tracker,
                pipeline_id="pipe-0001",
            )
        assert excinfo.value.code == "PIPE_PROVISION_ARTIFACT_MISSING"
        assert provisioner.created == []
        assert tracker.count == 0


# ---------------------------------------------------------------------------
# Coordinator — bounded parallelism
# ---------------------------------------------------------------------------


class TestBoundedParallelism:
    """**R4.2** — ``ThreadPoolExecutor(max_workers=10)`` caps in-flight calls."""

    def test_12_submissions_never_exceed_max_workers_in_flight(self) -> None:
        # Twelve creates, each sleeping long enough that all three "extra"
        # submissions get queued while the pool is saturated.
        nodes = [_node(f"i-{i:02d}", f"n{i:02d}") for i in range(12)]
        diff = ResourceDiff(lambdas_to_create=list(nodes))
        provisioner = _ProvisionerSpy(create_delay=0.05)
        tracker = ResourceTracker()

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=nodes,
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
            max_workers=10,
        )

        # All 12 Lambdas end up in the result map.
        assert len(result) == 12
        # But we never had more than 10 in flight concurrently.
        assert provisioner.max_inflight <= 10
        # All 12 creates landed in the tracker so rollback could remove them.
        assert tracker.count == 12


# ---------------------------------------------------------------------------
# Coordinator — throttle retry
# ---------------------------------------------------------------------------


class TestThrottleRetry:
    """**R4.3** — ``TooManyRequestsException`` retries up to 3 times."""

    def test_two_throttles_then_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(time, "sleep", lambda _s: None)

        node = _node("i-1", "email")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy(create_throttles={"i-1": 2})
        tracker = ResourceTracker()

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
            max_retries=3,
        )

        assert "email" in result
        assert len(provisioner.created) == 1
        assert tracker.count == 1


# ---------------------------------------------------------------------------
# Coordinator — failure draining
# ---------------------------------------------------------------------------


class TestFailureDrainsInFlight:
    """**R4.7** — On failure, in-flight futures settle before propagation."""

    def test_failure_preserves_successful_creates_in_tracker(self) -> None:
        # Three creates; the middle one raises. The other two should still
        # complete and register with the tracker so the outer rollback can
        # delete them.
        nodes = [_node(f"i-{i}", f"n{i}") for i in (1, 2, 3)]
        diff = ResourceDiff(lambdas_to_create=list(nodes))
        provisioner = _ProvisionerSpy(
            create_delay=0.01,
            create_error_on_instance_id="i-2",
        )
        tracker = ResourceTracker()

        with pytest.raises(DeployError) as excinfo:
            provision_lambdas_parallel(
                diff=diff,
                nodes=nodes,
                role_arn="arn:aws:iam::123:role/r",
                provisioner=provisioner,  # type: ignore[arg-type]
                artifact_resolver=_default_artifact_resolver,
                tracker=tracker,
                pipeline_id="pipe-0001",
                max_workers=3,
            )

        assert excinfo.value.code == "PIPE_PROVISION_GENERIC"
        # Exactly two creates succeeded (the other two nodes). They must be
        # tracked so the caller's rollback can delete them.
        assert len(provisioner.created) == 2
        assert tracker.count == 2


# ---------------------------------------------------------------------------
# Coordinator — update + delete paths
# ---------------------------------------------------------------------------


class TestUpdatePaths:
    """Update-code and update-config paths do not track (edge)."""

    def test_update_code_returns_arn_and_does_not_track(self) -> None:
        node = _node("i-1", "email")
        diff = ResourceDiff(
            lambdas_to_update_code={"i-1": "s3://bucket/send-email/handler.zip"},
        )
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
        )

        assert "email" in result
        # update_code now routes through create_node_lambda for a FULL reconcile
        # (code + runtime + layers + env) via its ResourceConflict path, so the
        # node is reconciled rather than code-only updated.
        assert provisioner.created == [node]
        assert provisioner.updated_code == []
        assert tracker.count == 0  # updates are not tracked for rollback

    def test_update_config_returns_arn_and_does_not_track(self) -> None:
        node = _node("i-1", "email")
        diff = ResourceDiff(
            lambdas_to_update_config={"i-1": {"FOO": "bar"}},
        )
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
        )

        assert "email" in result
        assert provisioner.updated_config == [node]
        assert tracker.count == 0


class TestDeletePath:
    """Deletes are best-effort; tracker ignores them."""

    def test_delete_failure_is_swallowed(self, caplog: pytest.LogCaptureFixture) -> None:
        node = _node("i-keep", "keep")
        diff = ResourceDiff(
            lambdas_unchanged={"i-keep": "arn:keep"},
            lambdas_to_delete={"i-gone": "arn:gone"},
        )

        # Force the provisioner's delete to throw something other than
        # ResourceNotFoundException so safe_delete re-raises.
        provisioner = MagicMock()
        provisioner._s3 = _FakeS3Client()
        provisioner._delete_lambda.side_effect = RuntimeError("boom")
        tracker = ResourceTracker()

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
        )

        assert result == {"keep": "arn:keep"}
        provisioner._delete_lambda.assert_called_once_with("arn:gone")


# ---------------------------------------------------------------------------
# Runtime / layer / env threading
# ---------------------------------------------------------------------------


class TestRuntimeLayerEnvThreading:
    """Verify that node_definitions, service_env, and layer_arns_resolver are
    threaded correctly into create_node_lambda calls."""

    def test_nodejs_node_gets_nodejs_runtime_and_js_layer(self) -> None:
        """A nodejs24.x node definition must result in nodejs24.x runtime + JS layer."""
        node = _node("i-js", "js_proc", node_type="js-processor")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        node_definitions: dict[str, Any] = {
            "js-processor": {"runtime": "nodejs24.x", "artifact_s3_uri": "", "code_sha256": ""},
        }

        # Signature mirrors the real resolver: it also receives the
        # node's manifest-declared layers and node type.
        def layer_arns_resolver(
            runtime: str, *, node_layers: list[str] | None = None, node_type: str = ""
        ) -> list[str]:
            if runtime.startswith("nodejs"):
                return ["arn:aws:lambda:us-east-1:123:layer:node-middleware:5"]
            return ["arn:aws:lambda:us-east-1:123:layer:python-middleware:3"]

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
            node_definitions=node_definitions,
            service_env={"ASSET_SERVICE_URL": "https://api.example.com"},
            layer_arns_resolver=layer_arns_resolver,
        )

        assert "js_proc" in result
        assert len(provisioner.created) == 1
        assert provisioner.last_runtime == "nodejs24.x"
        assert provisioner.last_layer_arns == [
            "arn:aws:lambda:us-east-1:123:layer:node-middleware:5"
        ]
        assert provisioner.last_extra_env == {"ASSET_SERVICE_URL": "https://api.example.com"}

    def test_lambda_profile_memory_and_timeout_reach_provisioner(self) -> None:
        """Regression: a HEAVY node definition's memory_mb/timeout_s must reach
        create_node_lambda — they were computed from the catalog lambda_profile
        but silently dropped, so every node ran at the hardcoded 1024 MB (which
        OOMs heavy media nodes like blend-to-glb on large scenes)."""
        node = _node("i-heavy", "heavy_proc", node_type="blend-to-glb")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        node_definitions: dict[str, Any] = {
            "blend-to-glb": {
                "runtime": "python3.13",
                "artifact_s3_uri": "",
                "code_sha256": "",
                "memory_mb": 4096,
                "timeout_s": 900,
            },
        }

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
            node_definitions=node_definitions,
        )

        assert "heavy_proc" in result
        assert provisioner.last_memory_mb == 4096
        assert provisioner.last_timeout_s == 900

    def test_absent_profile_leaves_memory_and_timeout_default(self) -> None:
        """Without memory_mb/timeout_s in the definition the provisioner
        receives None (its own 1024/300 defaults apply)."""
        node = _node("i-plain", "plain_proc", node_type="plain-type")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
            node_definitions={
                "plain-type": {"runtime": "python3.13", "artifact_s3_uri": "", "code_sha256": ""}
            },
        )

        assert provisioner.last_memory_mb is None
        assert provisioner.last_timeout_s is None

    def test_python_node_gets_python_runtime_and_python_layer(self) -> None:
        """A python3.13 node definition must result in python3.13 runtime + Python layer."""
        node = _node("i-py", "py_proc", node_type="py-processor")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        node_definitions: dict[str, Any] = {
            "py-processor": {"runtime": "python3.13", "artifact_s3_uri": "", "code_sha256": ""},
        }

        # Signature mirrors the real resolver: it also receives the
        # node's manifest-declared layers and node type.
        def layer_arns_resolver(
            runtime: str, *, node_layers: list[str] | None = None, node_type: str = ""
        ) -> list[str]:
            if runtime.startswith("python"):
                return ["arn:aws:lambda:us-east-1:123:layer:python-middleware:3"]
            return ["arn:aws:lambda:us-east-1:123:layer:node-middleware:5"]

        result = provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
            node_definitions=node_definitions,
            layer_arns_resolver=layer_arns_resolver,
        )

        assert "py_proc" in result
        assert provisioner.last_runtime == "python3.13"
        assert provisioner.last_layer_arns == [
            "arn:aws:lambda:us-east-1:123:layer:python-middleware:3"
        ]

    def test_no_node_definitions_defaults_to_python_runtime(self) -> None:
        """Without node_definitions, runtime defaults to python3.13 and no layers are attached."""
        node = _node("i-def", "default_node", node_type="default-type")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy()
        tracker = ResourceTracker()

        provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=tracker,
            pipeline_id="pipe-0001",
        )

        assert provisioner.last_runtime == "python3.13"
        assert provisioner.last_layer_arns is None or provisioner.last_layer_arns == []


# ---------------------------------------------------------------------------
# The double cannot drift from the real provisioner
# ---------------------------------------------------------------------------


class TestSpyMatchesTheRealProvisioner:
    """Pin `_ProvisionerSpy` to `PipelineProvisioner`'s real signature.

    `_ProvisionerSpy` is injected in place of the real provisioner, so a kwarg
    added to production but not to the spy turns every test in this module red
    with a `TypeError` that names the SPY — pointing at the test instead of at
    the change that caused it. That is exactly how `recreate_on_conflict`
    (the orphan-function recreate) broke this suite. Comparing the
    signatures directly fails once, in one place, with the missing name.
    """

    @staticmethod
    def _kwonly(func) -> set[str]:
        import inspect

        return {
            name
            for name, p in inspect.signature(func).parameters.items()
            if p.kind is inspect.Parameter.KEYWORD_ONLY
        }

    def test_create_node_lambda_accepts_every_production_kwarg(self) -> None:
        from infra.provisioner import PipelineProvisioner

        real = self._kwonly(PipelineProvisioner.create_node_lambda)
        spy = self._kwonly(_ProvisionerSpy.create_node_lambda)
        missing = real - spy
        assert not missing, (
            f"_ProvisionerSpy.create_node_lambda is missing {sorted(missing)} — "
            "add them to the double so the coordinator tests keep exercising the "
            "real call shape"
        )

    def test_create_routed_nodes_are_recreated_on_conflict(self) -> None:
        """The kwarg the drift hid: a CREATE-routed node whose function already
        exists is an orphan of a failed deploy, and its managed-key env-decrypt
        grant may be bound to a dead RoleId. Recreating re-mints the grant; an
        in-place update ships a function that fails every cold start."""
        node = _node("i-recreate", "recreate_me")
        diff = ResourceDiff(lambdas_to_create=[node])
        provisioner = _ProvisionerSpy()
        provision_lambdas_parallel(
            diff=diff,
            nodes=[node],
            role_arn="arn:aws:iam::123:role/r",
            provisioner=provisioner,  # type: ignore[arg-type]
            artifact_resolver=_default_artifact_resolver,
            tracker=ResourceTracker(),
            pipeline_id="pipe-0001",
        )
        assert provisioner.last_recreate_on_conflict is True
