"""Unit tests for the five pipeline node handlers (Python + TS).

Covers task 13.6:

- ``send-email``: variable interpolation, multi-recipient parsing,
  ``ClientError`` propagation (moto ``mock_aws`` with the SES v2
  client).
- ``image-generation``: Models Service job submission + polling
  (``ctx.models``), base64 decode, and PNG artifact save — driven via the
  undecorated ``execute`` with a mock context (no provider SDK in the node).
- ``conditional-branch``: exact match (eq), default routing, nested field
  paths, missing path (treated as no-match → default).  Replaces the
  retired ``switch-case`` node — migration note: switch-case
  ``match_field`` + ``cases[{value, label}]`` maps to conditional-branch
  ``branches[{id, label, field, operator:"eq", value}]`` plus a mandatory
  ``default`` output (always present).
- ``image-metadata-extract``: TypeScript
  file-presence + ``package.json`` contract checks. The full behavioural
  suite belongs in a Vitest project co-located with the handler and is
  out of scope for this task.

"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover - exercised only when moto is missing
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# ---------------------------------------------------------------------------
# Path wiring so `node_middleware` and the handler modules import cleanly
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[3]
_LAYER_PYTHON_DIR = _REPO_ROOT / "layers" / "node-middleware-python" / "python"
if str(_LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(_LAYER_PYTHON_DIR))

_SEND_EMAIL_DIR = _REPO_ROOT / "extensions" / "nodes" / "send-email" / "1.0.0" / "src"
_IMAGE_GEN_DIR = _REPO_ROOT / "extensions" / "nodes" / "image-generation" / "1.0.0" / "src"
_CONDITIONAL_BRANCH_DIR = (
    _REPO_ROOT / "extensions" / "nodes" / "conditional-branch" / "1.0.0" / "src"
)
_METADATA_DIR = _REPO_ROOT / "extensions" / "nodes" / "image-metadata-extract" / "1.0.0" / "src"


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Import a handler.py file under a stable module name for tests."""
    spec = importlib.util.spec_from_file_location(name, path / "handler.py")
    assert spec and spec.loader, f"Failed to load spec for {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Common fixtures
# ---------------------------------------------------------------------------

DATA_BUCKET = "pipeline-data-test"
TENANT_ID = "t-1"
PIPELINE_ID = "p-1"
EXECUTION_ID = "e-1"
INSTANCE_ID = "n_001"
EXECUTION_PREFIX = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"


class _LambdaContext:
    """Minimal stand-in for ``aws_lambda_powertools`` Lambda context."""

    @staticmethod
    def get_remaining_time_in_millis() -> int:
        return 60_000


@pytest.fixture()
def lambda_context() -> _LambdaContext:
    return _LambdaContext()


def _build_event(
    *,
    config: dict[str, Any],
    node_id: str,
    version: str,
    data_bucket: str = DATA_BUCKET,
    instance_id: str = INSTANCE_ID,
) -> dict[str, Any]:
    key = f"{EXECUTION_PREFIX}nodes/{instance_id}/input.json"
    return {
        "payload_uri": f"s3://{data_bucket}/{key}",
        "context": {
            "pipeline_id": PIPELINE_ID,
            "execution_id": EXECUTION_ID,
            "tenant_id": TENANT_ID,
            "node_id": node_id,
            "instance_id": instance_id,
            "version": version,
            "retry_attempt": 0,
            "config": config,
            "data_bucket": data_bucket,
            "execution_prefix": EXECUTION_PREFIX,
        },
    }


def _seed_input(
    s3_client: Any, input_data: dict[str, Any], *, instance_id: str = INSTANCE_ID
) -> str:
    key = f"{EXECUTION_PREFIX}nodes/{instance_id}/input.json"
    payload = {
        "data": input_data,
        "source_instance_id": "trigger",
        "source_handle": "",
        "artifacts": {},
    }
    s3_client.put_object(Bucket=DATA_BUCKET, Key=key, Body=json.dumps(payload))
    return key


# ===========================================================================
# TestSendEmail
# ===========================================================================


class TestSendEmail:
    """Validate variable interpolation, recipient parsing, and error flow."""

    def test_sends_email_with_template_interpolation(
        self,
        lambda_context: _LambdaContext,
    ) -> None:
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=DATA_BUCKET)
            _seed_input(s3, {"name": "Alice", "order_id": "o-42"})

            send_email = _load_module("send_email_handler_v2", _SEND_EMAIL_DIR)

            # Patch the module-level SES client accessor with a mock that
            # captures the outgoing request.
            mock_ses = MagicMock()
            mock_ses.send_email.return_value = {"MessageId": "msg-1"}
            send_email._sesv2_client = mock_ses

            event = _build_event(
                config={
                    "to_recipients": "{{name}}@example.com",
                    "subject": "Hello {{name}}",
                    "body": "Your order {{order_id}} is ready",
                    "content_type": "text",
                },
                node_id="send-email",
                version="1.0.0",
            )

            result = send_email.execute(event, lambda_context)

            assert result["status"] == "completed"
            assert mock_ses.send_email.call_count == 1
            call_kwargs = mock_ses.send_email.call_args.kwargs
            assert call_kwargs["Content"]["Simple"]["Subject"]["Data"] == "Hello Alice"
            assert (
                call_kwargs["Content"]["Simple"]["Body"]["Text"]["Data"]
                == "Your order o-42 is ready"
            )
            assert call_kwargs["Destination"]["ToAddresses"] == ["Alice@example.com"]

            # Clean up the module-level cache.
            send_email._sesv2_client = None

    def test_splits_recipients_on_newlines_and_commas(
        self,
        lambda_context: _LambdaContext,
    ) -> None:
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=DATA_BUCKET)
            _seed_input(s3, {})

            send_email = _load_module("send_email_handler_v2", _SEND_EMAIL_DIR)
            mock_ses = MagicMock()
            mock_ses.send_email.return_value = {"MessageId": "msg-2"}
            send_email._sesv2_client = mock_ses

            event = _build_event(
                config={
                    "to_recipients": "a@x.com\nb@x.com, c@x.com",
                    "cc": "d@x.com,e@x.com",
                    "bcc": "",
                    "subject": "Hi",
                    "body": "Body",
                    "content_type": "html",
                },
                node_id="send-email",
                version="1.0.0",
            )

            result = send_email.execute(event, lambda_context)

            assert result["status"] == "completed"
            call_kwargs = mock_ses.send_email.call_args.kwargs
            assert call_kwargs["Destination"]["ToAddresses"] == [
                "a@x.com",
                "b@x.com",
                "c@x.com",
            ]
            assert call_kwargs["Destination"]["CcAddresses"] == [
                "d@x.com",
                "e@x.com",
            ]
            assert call_kwargs["Destination"]["BccAddresses"] == []

            send_email._sesv2_client = None

    def test_client_error_reraises_classified_for_sfn(
        self,
        lambda_context: _LambdaContext,
    ) -> None:
        """No-swallow: a ClientError re-raises as a contract error class."""
        from node_middleware import NodeExecutionError

        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=DATA_BUCKET)
            _seed_input(s3, {})

            send_email = _load_module("send_email_handler_v2", _SEND_EMAIL_DIR)
            mock_ses = MagicMock()
            mock_ses.send_email.side_effect = ClientError(
                error_response={"Error": {"Code": "MessageRejected", "Message": "rejected"}},
                operation_name="SendEmail",
            )
            send_email._sesv2_client = mock_ses

            event = _build_event(
                config={
                    "to_recipients": "user@example.com",
                    "subject": "Hi",
                    "body": "Body",
                    "content_type": "html",
                },
                node_id="send-email",
                version="1.0.0",
            )

            # MessageRejected is not a recognised alias → unclassified
            # catch-all, honestly labeled and re-raised for Step Functions.
            with pytest.raises(NodeExecutionError, match="rejected"):
                send_email.execute(event, lambda_context)

            # error.json carries the contract shape.
            error_body = json.loads(
                s3.get_object(
                    Bucket=DATA_BUCKET,
                    Key=f"{EXECUTION_PREFIX}nodes/{INSTANCE_ID}/error.json",
                )["Body"].read(),
            )
            assert error_body["class"] == "NodeExecutionError"
            assert error_body["classified"] is False
            assert "rejected" in error_body["message"].lower()

            send_email._sesv2_client = None


# ===========================================================================
# TestImageGeneration
# ===========================================================================


class TestImageGeneration:
    """Exercise the Models Service image-generation flow.

    The node delegates provider payload building and the model call to the
    Models Service (``ctx.models``): it submits an async image job, polls it
    to completion, decodes the first returned image, and saves it as a PNG
    artifact. No provider SDK / Bedrock client lives in the node anymore, so
    these tests drive the pure node body via the undecorated ``execute`` with
    a mock ``ctx``; the polling / failure / timeout paths are covered against
    ``_wait_for_job`` directly with an injected clock so no real waiting
    occurs.
    """

    def _load(self) -> types.ModuleType:
        return _load_module("image_generation_handler_v120", _IMAGE_GEN_DIR)

    @staticmethod
    def _ctx(config: dict[str, Any]) -> MagicMock:
        """A mock NodeContext exposing only what ``execute`` touches."""
        ctx = MagicMock()
        ctx.config = config
        ctx.save_artifact.return_value = (
            f"s3://{DATA_BUCKET}/{EXECUTION_PREFIX}nodes/{INSTANCE_ID}"
            "/artifacts/generated-abcd1234.png"
        )
        return ctx

    @staticmethod
    def _run_execute(module: types.ModuleType, ctx: MagicMock, data: dict[str, Any]) -> Any:
        # Invoke the undecorated node body directly with a mock context. The
        # @node_handler middleware (event parsing, S3 input/output) has its own
        # exhaustive suite in the node-middleware layer.
        return module.execute.__wrapped__(ctx, types.SimpleNamespace(data=data))

    def test_missing_prompt_raises(self) -> None:
        image_gen = self._load()
        ctx = self._ctx({"model": "img-model", "prompt": ""})
        with pytest.raises(ValueError, match="prompt"):
            self._run_execute(image_gen, ctx, {})

    def test_missing_model_raises(self) -> None:
        image_gen = self._load()
        ctx = self._ctx({"prompt": "a cat"})
        with pytest.raises(ValueError, match="model"):
            self._run_execute(image_gen, ctx, {})

    def test_missing_job_id_raises(self) -> None:
        image_gen = self._load()
        ctx = self._ctx({"model": "img-model", "prompt": "a cat"})
        ctx.models.generate_image.return_value = {}  # no jobId returned
        with pytest.raises(RuntimeError, match="job id"):
            self._run_execute(image_gen, ctx, {})

    def test_wait_for_job_polls_until_succeeded(self) -> None:
        image_gen = self._load()
        ctx = MagicMock()
        ctx.models.get_job.side_effect = [
            {"status": "queued"},
            {"status": "running"},
            {"status": "succeeded", "mediaOutputs": [{"base64": "eA=="}]},
        ]
        sleeps: list[float] = []
        job = image_gen._wait_for_job(
            ctx,
            "job-1",
            interval_seconds=1.0,
            max_wait_seconds=100.0,
            sleep_fn=sleeps.append,
            monotonic_fn=lambda: 0.0,
        )
        assert job["status"] == "succeeded"
        assert ctx.models.get_job.call_count == 3
        # One sleep between each poll, none after the terminal success.
        assert sleeps == [1.0, 1.0]

    def test_wait_for_job_raises_on_failed(self) -> None:
        image_gen = self._load()
        ctx = MagicMock()
        ctx.models.get_job.return_value = {
            "status": "failed",
            "result": {"error": {"message": "provider boom"}},
        }
        with pytest.raises(RuntimeError, match="provider boom"):
            image_gen._wait_for_job(
                ctx, "job-1", sleep_fn=lambda _s: None, monotonic_fn=lambda: 0.0
            )

    def test_wait_for_job_raises_on_timeout(self) -> None:
        image_gen = self._load()
        ctx = MagicMock()
        ctx.models.get_job.return_value = {"status": "running"}
        with pytest.raises(TimeoutError):
            image_gen._wait_for_job(
                ctx,
                "job-1",
                max_wait_seconds=0.0,
                sleep_fn=lambda _s: None,
                monotonic_fn=lambda: 0.0,
            )

    def test_submits_job_polls_and_saves_decoded_artifact(self) -> None:
        image_gen = self._load()
        png = b"\x89PNG\r\n\x1a\nHELLO-IMAGE"
        b64 = base64.b64encode(png).decode()
        ctx = self._ctx(
            {
                "model": {"kind": "alias", "aliasId": "img-alias"},
                "prompt": "A serene {{topic}} at sunset",
                "width": 512,
                "height": 512,
            }
        )
        ctx.models.generate_image.return_value = {"jobId": "job-42"}
        ctx.models.get_job.return_value = {
            "status": "succeeded",
            "provider": "stability",
            "providerModelId": "stable-diffusion-xl-v1",
            "mediaOutputs": [{"base64": b64}],
        }

        result = self._run_execute(image_gen, ctx, {"topic": "mountains"})

        # Job submitted with the interpolated prompt + requested size.
        ctx.models.generate_image.assert_called_once()
        submit = ctx.models.generate_image.call_args.kwargs
        assert submit["model"] == {"kind": "alias", "aliasId": "img-alias"}
        assert submit["prompt"] == "A serene mountains at sunset"
        assert submit["config"]["size"] == "512x512"
        # The decoded PNG bytes are saved as the node artifact.
        ctx.save_artifact.assert_called_once()
        saved = ctx.save_artifact.call_args.kwargs
        assert saved["data"] == png
        assert saved["content_type"] == "image/png"
        # Output data contract.
        assert result.data["artifact_uri"] == ctx.save_artifact.return_value
        assert result.data["job_id"] == "job-42"
        assert result.data["prompt"] == "A serene mountains at sunset"
        assert result.data["provider"] == "stability"
        assert result.data["model"] == "stable-diffusion-xl-v1"
        assert result.data["width"] == 512
        assert result.data["height"] == 512
        assert saved["name"] in result.artifacts

    def test_base64_decoded_correctly(self) -> None:
        image_gen = self._load()
        known_bytes = b"\x89PNG-KNOWN-BYTES-0123456789"
        ctx = self._ctx({"model": "img-model", "prompt": "a dog", "width": 256, "height": 256})
        ctx.models.generate_image.return_value = {"jobId": "j-1"}
        ctx.models.get_job.return_value = {
            "status": "succeeded",
            "mediaOutputs": [{"base64": base64.b64encode(known_bytes).decode()}],
        }

        self._run_execute(image_gen, ctx, {})

        # The exact decoded bytes are what gets persisted as the artifact.
        assert ctx.save_artifact.call_args.kwargs["data"] == known_bytes


# ===========================================================================
# TestConditionalBranch
# (replaces the retired TestSwitchCase — switch-case node removed in favour
#  of conditional-branch.  Migration: switch-case match_field + cases[{value,
#  label}] → conditional-branch branches[{id, label, field, operator:"eq",
#  value}] + mandatory "default" output.)
# ===========================================================================


class TestConditionalBranch:
    """Pure-Python routing logic: no AWS calls beyond middleware S3 writes.

    Tests mirror the four scenarios that TestSwitchCase covered, expressed
    via conditional-branch's ``eq`` operator so the semantics are identical.
    The output key is now ``branch_{id}`` (not ``case_{value}``).
    """

    def _run(
        self,
        *,
        field: str,
        branches: list[dict],
        input_data: dict[str, Any],
        lambda_context: _LambdaContext,
    ) -> dict[str, Any]:
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=DATA_BUCKET)
            _seed_input(s3, input_data)

            cond_branch = _load_module("conditional_branch_handler", _CONDITIONAL_BRANCH_DIR)
            # Inject field into each branch entry (mirrors switch-case match_field)
            full_branches = [{"field": field, **b} for b in branches]
            event = _build_event(
                config={"branches": full_branches},
                node_id="conditional-branch",
                version="1.0.0",
            )
            # conditional-branch's @node_handler entry point is ``handler``
            result = cond_branch.handler(event, lambda_context)
            out_key = f"{EXECUTION_PREFIX}nodes/{INSTANCE_ID}/output.json"
            output = json.loads(
                s3.get_object(Bucket=DATA_BUCKET, Key=out_key)["Body"].read(),
            )
            return {"response": result, "output": output}

    def test_exact_match_routes_to_branch(self, lambda_context: _LambdaContext) -> None:
        """Mirrors switch-case exact-match test: field == value → branch_{id}.

        conditional-branch emits routing_key on the SFN response dict as
        ``routed_to``; output.json contains only the passthrough data.
        """
        res = self._run(
            field="status",
            branches=[
                {"id": "approved", "label": "Approved", "operator": "eq", "value": "approved"},
                {"id": "rejected", "label": "Rejected", "operator": "eq", "value": "rejected"},
            ],
            input_data={"status": "approved"},
            lambda_context=lambda_context,
        )
        assert res["response"]["status"] == "completed"
        assert res["response"]["routed_to"] == "branch_approved"

    def test_no_match_routes_to_default(self, lambda_context: _LambdaContext) -> None:
        """Mirrors switch-case no-match test: unrecognised value → default."""
        res = self._run(
            field="status",
            branches=[
                {"id": "approved", "label": "Approved", "operator": "eq", "value": "approved"},
            ],
            input_data={"status": "rejected"},
            lambda_context=lambda_context,
        )
        assert res["response"]["routed_to"] == "default"

    def test_nested_field_path(self, lambda_context: _LambdaContext) -> None:
        """Mirrors switch-case nested field-path test: dot-path resolution."""
        res = self._run(
            field="metadata.status",
            branches=[
                {"id": "approved", "label": "Approved", "operator": "eq", "value": "approved"},
            ],
            input_data={"metadata": {"status": "approved"}},
            lambda_context=lambda_context,
        )
        assert res["response"]["routed_to"] == "branch_approved"

    def test_missing_path_routes_to_default(self, lambda_context: _LambdaContext) -> None:
        """Mirrors switch-case missing-path test: absent path → no-match → default."""
        res = self._run(
            field="foo.bar",
            branches=[
                {"id": "x", "label": "X", "operator": "eq", "value": "x"},
            ],
            input_data={},
            lambda_context=lambda_context,
        )
        assert res["response"]["routed_to"] == "default"

    def test_original_data_passed_through(self, lambda_context: _LambdaContext) -> None:
        """Mirrors switch-case data-passthrough test: payload forwarded unchanged.

        conditional-branch forwards ``inputs.data`` unchanged as the node
        output. output.json is the node-IO envelope, so the passthrough payload
        lives under ``data``; the routing decision rides on the SFN response
        (``routed_to``) and the envelope's ``source_handle``.
        """
        data = {"status": "approved", "user": {"name": "Alice"}, "count": 3}
        res = self._run(
            field="status",
            branches=[
                {"id": "approved", "label": "Approved", "operator": "eq", "value": "approved"},
            ],
            input_data=data,
            lambda_context=lambda_context,
        )
        # Envelope: {data, source_instance_id, source_handle, artifacts}.
        assert res["output"]["data"] == data
        assert res["output"]["source_handle"] == "branch_approved"


# ===========================================================================
# Contract tests for TypeScript handlers
# ===========================================================================


class TestImageMetadataExtractContract:
    """Surface-level contract checks for the TS handler source file.

    These used to assert the handler EXPORTED its own ``parseS3Uri`` /
    ``readInputJson`` / ``writeJson``, i.e. they pinned a hand-rolled copy of the
    middleware contract in place. Each JS node re-implementing that contract is
    what let the runtimes drift: the nodes wrote their documents to S3 and never
    published the ``NodeRun*`` events that report them, so every JS node's step
    inspector was empty. The handlers now run inside the JS ``nodeHandler``
    wrapper — the peer of the Python ``@node_handler`` — and these tests pin the
    absence of the duplication instead.
    """

    def test_handler_runs_inside_the_middleware_wrapper(self) -> None:
        handler_ts = _METADATA_DIR / "handler.ts"
        assert handler_ts.exists(), f"{handler_ts} must exist"
        content = handler_ts.read_text()
        assert "nodeHandler(" in content, (
            "the handler must be wrapped in nodeHandler so the middleware owns "
            "input resolution, document persistence, lineage events and metering"
        )
        assert "node_middleware/index" in content

    def test_handler_does_not_reimplement_the_contract(self) -> None:
        content = (_METADATA_DIR / "handler.ts").read_text()
        for banned in (
            "export const parseS3Uri",
            "export const readInputJson",
            "export const resolveNodeInput",
            "export const writeJson",
            "PutObjectCommand",
        ):
            assert banned not in content, (
                f"{banned} is the middleware's job. A per-node copy is how the "
                "two runtimes drifted apart."
            )

    def test_package_json_declares_required_deps(self) -> None:
        pkg_path = _METADATA_DIR / "package.json"
        assert pkg_path.exists()
        pkg = json.loads(pkg_path.read_text())
        assert "sharp" in pkg["dependencies"]
        # The bundled middleware dynamically imports both SDK clients; esbuild
        # resolves those bare specifiers through THIS node's node_modules.
        assert "@aws-sdk/client-s3" in pkg["dependencies"]
        assert "@aws-sdk/client-eventbridge" in pkg["dependencies"]


# ---------------------------------------------------------------------------
# NOTE — full behavioural tests for the TypeScript handlers (mocking S3,
# running real Sharp resizes, asserting dimensions and content-types)
# belong in a Vitest project co-located with each handler:
#
#   extensions/nodes/image-metadata-extract/1.0.0/src/handler.test.ts
#
# Those are out of scope for this Python-only test module.
# ---------------------------------------------------------------------------
