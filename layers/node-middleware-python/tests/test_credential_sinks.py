"""End to end through ``@node_handler``: a node's API key reaches no sink.

A real invocation (moto S3 + Secrets Manager) of a node that is bound to an
integration and then does every careless thing with its key: logs it, prints it,
raises with it, returns it. The assertions read back everything the run wrote.

"""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import patch

import pytest
from medialake_node_core import redaction
from medialake_node_core.credentials import ENV_VAR
from medialake_node_core.events import NodeRunCompleted
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
from node_middleware.errors import NodeContractError, NodePermanentError

from .conftest import DATA_BUCKET, seed_input

KEY = "live-api-key-0123456789"
SECRETS_VALUE = "config-secret-abcdef"


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def __call__(self, ctx: Any, event: Any) -> None:
        self.events.append(event)

    @property
    def completed(self) -> list[NodeRunCompleted]:
        return [e for e in self.events if isinstance(e, NodeRunCompleted)]


@pytest.fixture()
def recorder():
    rec = _Recorder()
    with patch("node_middleware.decorator._publish_lineage_event", side_effect=rec):
        yield rec


@pytest.fixture()
def bound(secrets_client, monkeypatch) -> str:
    """Bind ``europeanaIntegration`` to a real (moto) secret the way deploy would."""
    arn = secrets_client.create_secret(
        Name="m2-dev/tenant-abc/integration/int-1",
        SecretString=json.dumps({"apiKey": KEY}),
        Tags=[{"Key": "tenant_id", "Value": "tenant-abc"}],
    )["ARN"]
    monkeypatch.setenv(
        ENV_VAR,
        json.dumps(
            {
                "europeanaIntegration": {
                    "integrationId": "int-1",
                    "secretArn": arn,
                    "authMethod": "api_key",
                    "provider": "europeana",
                    "hosts": ["api.europeana.eu"],
                }
            }
        ),
    )
    return arn


def _all_written(s3_client) -> str:
    """Every object the run wrote, concatenated."""
    listing = s3_client.list_objects_v2(Bucket=DATA_BUCKET).get("Contents") or []
    return "\n".join(
        s3_client.get_object(Bucket=DATA_BUCKET, Key=o["Key"])["Body"]
        .read()
        .decode("utf-8", "replace")
        for o in listing
    )


def _keys_written(s3_client) -> list[str]:
    listing = s3_client.list_objects_v2(Bucket=DATA_BUCKET).get("Contents") or []
    return [o["Key"] for o in listing]


class TestSinks:
    def test_logged_printed_and_raised_key_reaches_no_sink(
        self, s3_client, bound, base_event, lambda_context, recorder, caplog, capsys
    ) -> None:
        seed_input(s3_client)
        node_log = logging.getLogger("test.node.careless")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            cred = ctx.credentials.require("europeanaIntegration")
            node_log.warning("using key %s", cred.secret)
            ctx.logger.warning("powertools %s", cred.secret)
            print(f"printed {cred.secret}")
            raise ValueError(f"provider rejected {cred.secret}")

        caplog.set_level(logging.INFO)
        with pytest.raises(NodePermanentError) as info:
            execute(base_event, lambda_context)

        # The raised exception (Lambda errorMessage / Step Functions Cause).
        assert KEY not in str(info.value)
        assert info.value.__cause__ is None and info.value.__context__ is None
        # S3: error.json and everything else.
        written = _all_written(s3_client)
        assert "error.json" in "".join(_keys_written(s3_client))
        assert KEY not in written
        assert "[REDACTED:europeanaIntegration]" in written
        # The lineage event.
        completed = recorder.completed[0]
        assert KEY not in json.dumps(completed.to_detail(), default=str)
        # Logs and stdout.
        assert KEY not in caplog.text
        assert "[REDACTED:europeanaIntegration]" in caplog.text
        assert KEY not in capsys.readouterr().out

    def test_a_key_in_the_output_fails_the_step_and_is_not_written(
        self, s3_client, bound, base_event, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            cred = ctx.credentials.require("europeanaIntegration")
            return NodeOutput(data={"debug": {"key": cred.secret}})

        with pytest.raises(NodeContractError) as info:
            execute(base_event, lambda_context)

        assert "refusing to write a credential" in str(info.value)
        assert KEY not in str(info.value)
        assert not any(k.endswith("/output.json") for k in _keys_written(s3_client))
        assert KEY not in _all_written(s3_client)
        assert recorder.completed[0].status == "failed"

    def test_url_encoded_key_in_an_artifact_is_refused(
        self, s3_client, bound, base_event, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            secret = ctx.credentials.require("europeanaIntegration").secret
            url = f"https://api.europeana.eu/x?wskey={secret}"
            return NodeOutput(data={}, artifacts={"trace.txt": url.encode()})

        with pytest.raises(NodeContractError):
            execute(base_event, lambda_context)
        assert KEY not in _all_written(s3_client)


class TestLifecycle:
    def test_calls_document_is_kept_and_carries_no_key(
        self, s3_client, bound, base_event, lambda_context, recorder
    ) -> None:
        """The call recorder captures the handler's AWS SDK calls — including the
        Secrets Manager read ``ctx.credentials`` makes. The step must still get its
        calls.json (S3Helpers refuses any write carrying a registered secret), with
        the value gone from it."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.credentials.require("europeanaIntegration")
            return {"ok": True}

        execute(base_event, lambda_context)

        uri = (recorder.completed[0].document_uris or {}).get("calls")
        assert uri, "calls.json was dropped"
        bucket, key = uri.removeprefix("s3://").split("/", 1)
        doc = json.loads(s3_client.get_object(Bucket=bucket, Key=key)["Body"].read())
        assert "GetSecretValue" in [c["operation"] for c in doc["calls"]]
        assert KEY not in _all_written(s3_client)

    def test_successful_run_reports_integrations_used_and_clears_the_redactor(
        self, s3_client, bound, base_event, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.credentials.require("europeanaIntegration")
            return {"ok": True}

        execute(base_event, lambda_context)

        used = recorder.completed[0].integrations_used
        assert used and used[0]["field"] == "europeanaIntegration"
        assert used[0]["integration_id"] == "int-1"
        assert used[0]["version_id"]
        assert redaction.current() is None

    def test_unbound_optional_field_costs_nothing(
        self, s3_client, secrets_client, base_event, lambda_context, recorder, monkeypatch
    ) -> None:
        monkeypatch.delenv(ENV_VAR, raising=False)
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"bound": ctx.credentials.optional("europeanaIntegration") is not None}

        execute(base_event, lambda_context)
        assert recorder.completed[0].status == "succeeded"
        assert recorder.completed[0].integrations_used is None

    def test_external_http_is_wired_with_the_invocation_deadline(
        self, s3_client, base_event, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["remaining"] = ctx.external_http.remaining()
            seen["store"] = ctx.external_http.credentials is ctx.credentials
            return {}

        execute(base_event, lambda_context)
        # 600 s remaining, less the 30 s timeout-guard margin and 2 s of headroom.
        assert 560 < seen["remaining"] <= 568
        assert seen["store"] is True


class TestSecretsPlaceholders:
    def test_placeholder_value_is_scrubbed_from_logs_and_errors(
        self, s3_client, secrets_client, base_event, lambda_context, recorder, caplog
    ) -> None:
        seed_input(s3_client)
        secrets_client.create_secret(Name="api/token", SecretString=SECRETS_VALUE)
        base_event["context"]["config"] = {"token": "{{secrets.api/token}}"}
        node_log = logging.getLogger("test.node.placeholder")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            node_log.warning("token %s; ctx %r", ctx.config["token"], ctx)
            raise ValueError(f"bad token {ctx.config['token']}")

        caplog.set_level(logging.INFO)
        with pytest.raises(NodePermanentError) as info:
            execute(base_event, lambda_context)
        assert SECRETS_VALUE not in str(info.value)
        assert SECRETS_VALUE not in caplog.text
        assert SECRETS_VALUE not in _all_written(s3_client)

    def test_context_repr_omits_config(self) -> None:
        ctx = NodeContext(
            pipeline_id="p",
            execution_id="e",
            correlation_id="c",
            tenant_id="t",
            node_id="n",
            instance_id="i",
            version="1",
            config={"token": SECRETS_VALUE},
        )
        assert SECRETS_VALUE not in repr(ctx)
