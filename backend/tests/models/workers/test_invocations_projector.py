"""Unit tests for the invocations projector — DynamoDB Streams → conformed fact → SQS.

Pins the mapping decisions that would otherwise be invisible: only INV# rows are
projected (a JOB# row is the mechanism, not a second invocation), the start time is
derived from executedAt minus latencyMs so duration stays consistent, alias goes to
attributes while the logical model is the scope, and an unprojectable row is isolated
rather than blocking the stream.

"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

QUEUE = "https://sqs.us-east-1.amazonaws.com/1/m2-dev-models-invocations"


def _ddb(value: object) -> dict:
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, (int, float)):
        return {"N": str(value)}
    if isinstance(value, dict):
        return {"M": {k: _ddb(v) for k, v in value.items()}}
    if value is None:
        return {"NULL": True}
    return {"S": str(value)}


def _image(**overrides: object) -> dict:
    item: dict = {
        "tenantId": "t-1",
        "invocationId": "i-1",
        "logicalModelId": "claude-sonnet-4-5",
        "aliasId": "my-alias",
        "provider": "bedrock",
        "providerModelId": "anthropic.claude-sonnet-4-5",
        "region": "us-east-1",
        "invocationType": "chat",
        "mode": "sync",
        "status": "success",
        "latencyMs": 1500,
        "executedAt": "2026-08-29T04:00:12.500+00:00",
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "sourceService": "models-api",
    }
    item.update(overrides)
    return {k: _ddb(v) for k, v in item.items()}


def _record(sk: str = "INV#2026-08-29T04:00:12.500+00:00#i-1", event: str = "INSERT", **kw) -> dict:
    return {
        "eventName": event,
        "dynamodb": {
            "Keys": {"PK": {"S": "TENANT#t-1"}, "SK": {"S": sk}},
            "NewImage": kw.get("image", _image()),
            "SequenceNumber": kw.get("seq", "100"),
        },
    }


@pytest.fixture
def projector(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("INVOCATIONS_QUEUE_URL", QUEUE)
    from models.workers.invocations_projector import handler as mod

    client = MagicMock()
    client.send_message_batch.return_value = {}
    monkeypatch.setattr(mod, "sqs_client", lambda: client)
    return mod, client


def _bodies(client: MagicMock) -> list[dict]:
    bodies: list[dict] = []
    for call in client.send_message_batch.call_args_list:
        for entry in call.kwargs["Entries"]:
            bodies.append(json.loads(entry["MessageBody"]))
    return bodies


class TestWhatGetsProjected:
    def test_an_invocation_row_is_projected(self, projector) -> None:
        mod, client = projector
        mod.handler({"Records": [_record()]}, MagicMock())
        assert len(_bodies(client)) == 1

    def test_a_job_row_is_ignored(self, projector) -> None:
        """A job is the mechanism by which an invocation runs, not a second
        invocation — the invocation row is already written for a queued call, so
        archiving both would double-count every async call."""
        mod, client = projector
        mod.handler({"Records": [_record(sk="JOB#j-1")]}, MagicMock())
        client.send_message_batch.assert_not_called()

    def test_a_remove_is_ignored(self, projector) -> None:
        """Writes are continuous from INSERT/MODIFY; the cold row already exists
        long before the hot one expires, so TTL expiry has nothing to archive."""
        mod, client = projector
        mod.handler({"Records": [_record(event="REMOVE")]}, MagicMock())
        client.send_message_batch.assert_not_called()

    def test_a_modify_is_projected(self, projector) -> None:
        mod, client = projector
        mod.handler({"Records": [_record(event="MODIFY")]}, MagicMock())
        assert len(_bodies(client)) == 1

    def test_a_record_without_a_new_image_is_skipped(self, projector) -> None:
        mod, client = projector
        record = _record()
        del record["dynamodb"]["NewImage"]
        mod.handler({"Records": [record]}, MagicMock())
        client.send_message_batch.assert_not_called()


class TestTimingDerivation:
    def test_start_is_derived_from_executed_at_minus_latency(self, projector) -> None:
        """The record stores when the call was recorded plus how long it took, not
        a start and an end. Reporting the same instant for both would make the
        contract derive a zero duration for every call."""
        mod, client = projector
        mod.handler({"Records": [_record()]}, MagicMock())
        body = _bodies(client)[0]
        assert body["completed_at"] == "2026-08-29T04:00:12.500+00:00"
        assert body["started_at"] == "2026-08-29T04:00:11.000+00:00"
        assert body["duration_ms"] == 1500

    def test_zero_latency_still_produces_a_valid_pair(self, projector) -> None:
        mod, client = projector
        mod.handler({"Records": [_record(image=_image(latencyMs=0))]}, MagicMock())
        body = _bodies(client)[0]
        assert body["started_at"] == body["completed_at"]
        assert body["duration_ms"] == 0


class TestFieldMapping:
    def _body(self, projector, **image_overrides: object) -> dict:
        mod, client = projector
        mod.handler({"Records": [_record(image=_image(**image_overrides))]}, MagicMock())
        return _bodies(client)[0]

    def test_the_scope_is_the_logical_model(self, projector) -> None:
        """ "Last X for this thing" on the Models page means per model."""
        assert self._body(projector)["scope_id"] == "claude-sonnet-4-5"

    def test_the_alias_goes_to_attributes_not_the_scope(self, projector) -> None:
        """An alias is a pointer to a model, not the thing that ran."""
        body = self._body(projector)
        assert body["attributes"]["aliasId"] == "my-alias"

    def test_the_domain_is_models(self, projector) -> None:
        assert self._body(projector)["domain"] == "models"

    def test_success_maps_to_succeeded(self, projector) -> None:
        assert self._body(projector, status="success")["status"] == "SUCCEEDED"

    def test_error_maps_to_failed_and_carries_a_code(self, projector) -> None:
        body = self._body(projector, status="error", errorCode="THROTTLED")
        assert body["status"] == "FAILED"
        assert body["error_code"] == "THROTTLED"

    def test_a_failure_without_a_code_still_projects(self, projector) -> None:
        """The contract requires an error_code for FAILED, so a missing one becomes
        UNKNOWN rather than losing the record."""
        body = self._body(projector, status="error", errorCode=None)
        assert body["error_code"] == "UNKNOWN"

    def test_usage_is_carried_through(self, projector) -> None:
        assert self._body(projector)["usage"]["input_tokens"] == 100

    def test_usage_numbers_stay_numbers(self, projector) -> None:
        """TypeDeserializer yields Decimal, and json default=str would render it as
        a STRING. A usage count arriving as "100" cannot be summed by Athena
        without a cast at every read, and silently breaks any aggregation that
        forgets one."""
        usage = self._body(projector)["usage"]
        assert isinstance(usage["input_tokens"], int)
        assert not isinstance(usage["input_tokens"], bool)

    def test_a_fractional_usage_value_stays_a_float(self, projector) -> None:
        body = self._body(projector, usage={"seconds": 1.5})
        assert body["usage"]["seconds"] == 1.5

    def test_money_stays_an_exact_string_not_a_float(self, projector) -> None:
        """shared_utilities.cost's first rule is that money never goes through a
        float: one domain doing binary-float arithmetic makes cross-domain sums
        disagree by amounts nobody can explain."""
        body = self._body(projector, cost={"totalCost": "0.000123456789"})
        assert body["cost"]["total_cost"] == "0.000123456789"
        assert isinstance(body["cost"]["total_cost"], str)

    def test_cost_is_the_conformed_column_with_only_mapped_keys(self, projector) -> None:
        """The strict index rejects any key it does not map, so the nested
        ``appliedRates`` and the provenance must not ride along in ``cost``."""
        body = self._body(
            projector,
            cost={
                "totalCost": Decimal("0.00377196"),
                "currency": "USD",
                "appliedRates": {"inputTokens": Decimal("0.00033")},
                "pricingSource": "aws-price-list",
            },
        )
        assert body["cost"] == {"total_cost": "0.00377196", "currency": "USD", "status": "PRICED"}
        assert body["attributes"]["pricingSource"] == "aws-price-list"
        assert "cost" not in body["attributes"]

    def test_an_unpriced_call_carries_its_reason(self, projector) -> None:
        body = self._body(
            projector, cost={"totalCost": None, "currency": "USD", "reason": "PRICING_UNAVAILABLE"}
        )
        assert body["cost"] == {"currency": "USD", "status": "PRICING_UNAVAILABLE"}

    def test_unknown_caller_context_keys_are_dropped_not_fatal(self, projector) -> None:
        """The contract rejects an unknown attribution key, which would fail the
        whole record — so the projector filters instead of forwarding blindly."""
        body = self._body(projector, callerContext={"agent_id": "a-1", "bogus": "x"})
        assert body["caller_context"] == {"agent_id": "a-1"}

    def test_a_result_ref_becomes_the_log_ref(self, projector) -> None:
        body = self._body(
            projector,
            resultRef={
                "bucket": "b",
                "key": "k/1.json",
                "sizeBytes": 900000,
                "contentType": "application/json",
            },
        )
        assert body["log_ref"]["bucket"] == "b"
        assert body["log_ref"]["sizeBytes"] == 900000

    def test_no_log_ref_when_the_payload_was_inline(self, projector) -> None:
        assert "log_ref" not in self._body(projector)

    def test_domain_specific_fields_land_in_attributes(self, projector) -> None:
        attributes = self._body(projector)["attributes"]
        assert attributes["provider"] == "bedrock"
        assert attributes["invocationType"] == "chat"


class TestBatchingAndFailures:
    def test_entries_are_chunked_to_the_sqs_limit(self, projector) -> None:
        mod, client = projector
        records = [
            _record(
                sk=f"INV#2026-08-29T04:00:00.000+00:00#i-{n}", image=_image(invocationId=f"i-{n}")
            )
            for n in range(23)
        ]
        mod.handler({"Records": records}, MagicMock())
        sizes = [len(c.kwargs["Entries"]) for c in client.send_message_batch.call_args_list]
        assert sizes == [10, 10, 3]

    def test_each_message_is_stamped_with_its_tenant(self, projector) -> None:
        """A Streams batch can span tenants: one batch call per tenant, each stamped."""
        mod, client = projector
        records = [
            _record(image=_image(invocationId="i-a", tenantId="t-1")),
            _record(
                sk="INV#2026-08-29T04:00:13.000+00:00#i-b",
                image=_image(invocationId="i-b", tenantId="t-2"),
            ),
        ]
        mod.handler({"Records": records}, MagicMock())
        stamps = sorted(
            entry["MessageAttributes"]["tenant_id"]["StringValue"]
            for call in client.send_message_batch.call_args_list
            for entry in call.kwargs["Entries"]
        )
        assert stamps == ["t-1", "t-2"]
        assert len(client.send_message_batch.call_args_list) == 2

    def test_an_unprojectable_row_is_isolated(self, projector) -> None:
        """One malformed row must not block the stream behind it."""
        mod, client = projector
        bad = _record(seq="999", image={"tenantId": {"S": "t-1"}})  # no invocationId
        result = mod.handler({"Records": [_record(), bad]}, MagicMock())
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["999"]
        assert len(_bodies(client)) == 1

    def test_a_partial_sqs_rejection_fails_the_whole_streams_batch(self, projector) -> None:
        """The stream is replayable and the archiver's MERGE is idempotent, so a
        redelivery is a no-op — whereas partially-enqueued work with no record of
        which entries landed is not recoverable."""
        mod, client = projector
        client.send_message_batch.return_value = {"Failed": [{"Id": "0"}]}
        with pytest.raises(RuntimeError, match="rejected"):
            mod.handler({"Records": [_record()]}, MagicMock())

    def test_an_empty_batch_sends_nothing(self, projector) -> None:
        mod, client = projector
        assert mod.handler({"Records": []}, MagicMock()) == {"batchItemFailures": []}
        client.send_message_batch.assert_not_called()


class TestUsageKeysAreConformed:
    """The Models service names its usage quantities in camelCase.

    ``models/domain/cost-units.ts`` lists ``inputTokens``. The OpenSearch mapping is
    ``dynamic: strict`` and declares ``input_tokens``, so an un-normalised key is not a
    mis-mapped field — it is a REJECTED write, and the fast tier silently stops receiving
    invocations while the durable export keeps them.

    Found in a dev account: synthetic test data used snake_case and matched the mapping by
    accident, so every existing test passed while a real invocation would have been
    unindexable.
    """

    def _usage(self, projector, usage: dict) -> dict:
        mod, client = projector
        mod.handler({"Records": [_record(image=_image(usage=usage))]}, MagicMock())
        return _bodies(client)[0]["usage"]

    def test_camel_case_quantities_are_renamed(self, projector) -> None:
        usage = self._usage(projector, {"inputTokens": 900, "outputTokens": 400})
        assert usage == {"input_tokens": 900, "output_tokens": 400}

    def test_already_conformed_keys_are_untouched(self, projector) -> None:
        usage = self._usage(projector, {"input_tokens": 5})
        assert usage == {"input_tokens": 5}

    def test_an_unknown_quantity_still_reaches_the_export(self, projector) -> None:
        """Dropping it would lose a measurement; the cold schema decides what to keep, and
        only the INDEX is strict."""
        usage = self._usage(projector, {"widgets": 3})
        assert usage == {"widgets": 3}

    def test_every_conformed_usage_key_is_mapped_in_the_index(self) -> None:
        """The alignment this exists to guarantee. A conformed name the index does not
        declare is a rejected write under dynamic:strict."""
        from shared_utilities.invocation import USAGE_KEY_ALIASES
        from shared_utilities.invocation_index import (
            InvocationStreamNames,
            invocation_index_mapping,
        )

        mapped = set(
            invocation_index_mapping(InvocationStreamNames(prefix="x"))["mappings"]["properties"][
                "usage"
            ]["properties"]
        )
        # Token quantities must be declared. The log-pointer aliases (size_bytes,
        # content_type) live under log_ref, not usage, so they are excluded here.
        token_targets = {v for v in USAGE_KEY_ALIASES.values() if v.endswith("tokens")}
        assert token_targets <= mapped, f"unmapped in the index: {token_targets - mapped}"

    def test_every_models_billing_unit_reaches_a_mapped_index_field(self) -> None:
        """Every unit the Models service can bill must land on a declared index field.

        Read from the TypeScript source of truth rather than restated, so a unit added
        there fails here until the index declares it. The token-only check above missed
        `audioSeconds`: on a fresh deployment the first real audio invocation was
        rejected by the strict mapping, and the retried batch stalled the whole Models
        warm tier behind it.
        """
        import re
        from pathlib import Path

        from shared_utilities.invocation import USAGE_PASSTHROUGH_KEYS, normalise_usage_keys
        from shared_utilities.invocation_index import (
            InvocationStreamNames,
            invocation_index_mapping,
        )

        source = (
            Path(__file__).resolve().parents[3] / "src/models/domain/cost-units.ts"
        ).read_text(encoding="utf-8")
        block = re.search(r"USAGE_UNITS[^=]*=\s*\[(.*?)\]", source, re.S)
        assert block, "USAGE_UNITS not found in cost-units.ts"
        units = re.findall(r"'([A-Za-z]+)'", block.group(1))
        assert len(units) >= 10, units

        mapped = set(
            invocation_index_mapping(InvocationStreamNames(prefix="x"))["mappings"]["properties"][
                "usage"
            ]["properties"]
        )
        conformed = set(normalise_usage_keys(dict.fromkeys(units, 1)))
        assert conformed <= mapped, f"billing units the index would reject: {conformed - mapped}"
        assert mapped >= USAGE_PASSTHROUGH_KEYS
