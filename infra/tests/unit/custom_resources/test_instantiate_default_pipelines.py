"""Unit tests for the hydration custom-resource handler.

The handler is now a thin signed client over ``POST /templates/hydrate`` — the
reconciliation brain (version drift, modified-since-import retention, the
supersede) lives server-side and is tested in the backend. What must hold HERE:

* No synthetic API Gateway events and no fabricated claims exist in the source —
  the deleted code must stay deleted.
* Every call is SigV4-signed and carries the ``pipeline-hydration`` identity.
* Job polling waits for **settled** and applies the collision rule: idempotent
  skip on a fresh import, loud failure after a supersede.
* The CFN response contract: bounded failure reports (4096-byte cap) and a
  PhysicalResourceId echoed from the event on Update/Delete — the two defects
  that produced ``Response object is too long.`` and ``ROLLBACK_FAILED`` in
  production.
"""

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Load the handler under a UNIQUE module name (other custom-resource tests
# sys.path-import their own ``handler`` module — sharing the name would make
# whichever file imports first shadow the other).
_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "instantiate_default_pipelines"
    / "handler.py"
)
# The Lambda runs with this directory as its code root, so its sibling modules
# (caller_proof) import bare; mirror that here.
if str(_HANDLER_PATH.parent) not in sys.path:
    sys.path.insert(0, str(_HANDLER_PATH.parent))
_spec = importlib.util.spec_from_file_location(
    "instantiate_default_pipelines_handler", _HANDLER_PATH
)
assert _spec is not None and _spec.loader is not None
# The handler imports its vendored ``identity_proof`` sibling, as it does from
# /var/task. Appended, not inserted: every copy of that module is byte-identical.
if str(_HANDLER_PATH.parent) not in sys.path:
    sys.path.append(str(_HANDLER_PATH.parent))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
handler = _mod.handler


def _entry(**over) -> dict:
    entry = {
        "tenant_id": "default",
        "plane": "internal_template",
        "entry_id": "default-video-pipeline",
        "version": "1.2.2",
        "variables": {"pipeline_name": "Default-Video-Pipeline"},
    }
    entry.update(over)
    return entry


def _event(entries, request_type="Create", physical_id=None) -> dict:
    event = {
        "RequestType": request_type,
        "ResourceProperties": {"EntriesJson": json.dumps(entries)},
    }
    if physical_id:
        event["PhysicalResourceId"] = physical_id
    return event


class _Responses:
    """Scripted `_signed_request` double; records every call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []

    def __call__(self, method, path, *, body=None, tenant_id=None):
        self.calls.append({"method": method, "path": path, "body": body, "tenant_id": tenant_id})
        if not self.script:
            raise AssertionError(f"unexpected extra request: {method} {path}")
        return self.script.pop(0)


def _settled_job(rows, state="completed"):
    return {"data": {"settled": True, "state": state, "resourceStates": rows}}


class TestTheFabricatedClaimsAreGone:
    def test_no_synthetic_events_no_wildcard_claims_no_direct_invoke(self) -> None:
        """The docstring may DESCRIBE the deleted defect; the code may not BE it."""
        import ast

        tree = ast.parse(_HANDLER_PATH.read_text())
        # Strip the module docstring, then scan the remaining source-as-code.
        tree.body = [
            node
            for node in tree.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
        ]
        code = ast.unparse(tree)
        assert "_synthetic_event" not in code
        assert "*:*" not in code
        assert "custom:permissions" not in code
        assert "_CLAIMS" not in code
        assert "InvocationType" not in code  # no direct lambda.invoke
        assert "boto3.client" not in code
        # And what replaced them:
        assert "SigV4Auth" in code
        assert "/templates/hydrate" in code
        assert "X-Source-Service" in code

    def test_the_product_shot_builder_is_deleted(self) -> None:
        assert not (_HANDLER_PATH.parent.parent / "instantiate_product_shot_pipeline").exists(), (
            "the product-shot synthetic-event handler must stay deleted"
        )


class TestHydrationFlow:
    def test_noop_makes_one_call_and_succeeds(self, monkeypatch) -> None:
        responses = _Responses([(200, {"data": {"action": "noop"}})])
        monkeypatch.setattr(_mod, "_signed_request", responses)
        result = handler(_event([_entry()]), None)
        assert result["PhysicalResourceId"] == "instantiate-default-pipelines"
        assert len(responses.calls) == 1
        call = responses.calls[0]
        assert call["method"] == "POST"
        assert call["path"] == "/templates/hydrate"
        # Tenant + entry travel in the body — parameters of the call.
        assert call["body"]["tenantId"] == "default"
        assert call["body"]["entryId"] == "default-video-pipeline"
        # The header carries the SAME tenant: the authorizer fails closed on a
        # service call without X-Tenant-ID, and the route still
        # reads the target from the body — the two must agree.
        assert call["tenant_id"] == "default"

    def test_retained_modified_is_a_success_not_a_failure(self, monkeypatch) -> None:
        """The platform promised to retain a customised pipeline (6.4) —
        reporting that promise kept as a deploy failure would teach operators to
        delete the customisation."""
        responses = _Responses(
            [
                (
                    200,
                    {
                        "data": {
                            "action": "retained_modified",
                            "supersede": {
                                "retained": [{"runtimeResourceId": "pipe-1"}],
                                "deleted": [],
                            },
                        }
                    },
                )
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        handler(_event([_entry()]), None)  # must not raise

    def test_the_retained_summary_does_not_claim_a_tenant_edit(self) -> None:
        """The old wording was ``retained (modified since import)``, which asserts one.

        It is not evidence of one. The guard compares the resource's current ``updatedAt``
        against the timestamp recorded when the import *created* it, and hydration deploys
        the pipeline as part of hydrating it — so that write always postdates the recorded
        import time and an untouched default reads as modified forever. Measured on
        test deployment: created ``22:51:20.900220Z``, lineage stamp ``22:51:21Z``, deploy write
        ``22:51:52.635044Z``; all ten declined on a deploy where nothing had been edited.
        """
        summary = _mod._retained_summary(
            [{"runtimeResourceId": "pipe-1", "reason": "modified_since_import"}]
        )

        assert "pipe-1" in summary
        # States what was observed, not who did it.
        assert "written since its recorded import time" in summary
        # And says so explicitly, because the reader's next move otherwise is to go
        # looking for a tenant action that never happened.
        assert "NOT evidence of a tenant edit" in summary

    def test_the_retained_summary_carries_the_reason_code(self) -> None:
        # The route emits three distinct reason families (`hydration.py`): the
        # modification verdict (`modified_since_import` / `modification_unknown` — "we
        # checked and it changed" vs "we could not check"), `lineage_missing`, and a
        # delete refusal's own code. Flattening any of them into one sentence loses the
        # difference between a signal and a missing signal.
        for reason in (
            "modified_since_import",
            "modification_unknown",
            "lineage_missing",
            "PIPE_003",
        ):
            summary = _mod._retained_summary([{"runtimeResourceId": "pipe-1", "reason": reason}])
            assert reason in summary

    def test_the_retained_summary_names_every_retained_resource(self) -> None:
        summary = _mod._retained_summary(
            [
                {"runtimeResourceId": "pipe-1", "reason": "modified_since_import"},
                {"runtime_resource_id": "pipe-2", "reason": "modification_unknown"},
            ]
        )
        # Both envelope spellings, because the response has been seen in both.
        assert "pipe-1" in summary
        assert "pipe-2" in summary

    def test_the_retained_summary_survives_an_empty_detail_block(self) -> None:
        # A retained outcome with no rows is odd but must not blow up the deploy.
        assert "no detail returned" in _mod._retained_summary([])

    def test_a_retained_resource_with_no_reason_does_not_render_none(self) -> None:
        summary = _mod._retained_summary([{"runtimeResourceId": "pipe-1"}])
        assert "unspecified" in summary
        assert "None" not in summary

    def test_import_polls_the_job_to_settlement(self, monkeypatch) -> None:
        responses = _Responses(
            [
                (202, {"data": {"action": "imported", "job": {"jobId": "job-1"}}}),
                (200, {"data": {"settled": False, "state": "in_progress"}}),
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "default-video-pipeline",
                                "createStatus": "created",
                                "runtimeResourceId": "pipe-9",
                            }
                        ]
                    ),
                ),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        monkeypatch.setattr(_mod, "_JOB_POLL_INTERVAL_SECONDS", 0)
        handler(_event([_entry()]), None)
        poll = responses.calls[1]
        assert poll["method"] == "GET"
        assert poll["path"] == "/templates/imports/job-1"
        # The tenant-scoped read carries the tenant header.
        assert poll["tenant_id"] == "default"

    def test_fresh_import_name_collision_is_an_idempotent_skip(self, monkeypatch) -> None:
        responses = _Responses(
            [
                (202, {"data": {"action": "imported", "job": {"jobId": "job-1"}}}),
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "p",
                                "createStatus": "failed",
                                "errorMessage": "PIPE_003 name already exists",
                            }
                        ],
                        state="failed",
                    ),
                ),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        monkeypatch.setattr(_mod, "_JOB_POLL_INTERVAL_SECONDS", 0)
        handler(_event([_entry()]), None)  # must not raise

    def test_post_supersede_name_collision_fails_loudly(self, monkeypatch) -> None:
        """After a removal, a collision means the recreate
        genuinely failed — swallowing it reports success over no pipeline at all."""
        responses = _Responses(
            [
                (
                    202,
                    {
                        "data": {
                            "action": "superseded",
                            "job": {"jobId": "job-2"},
                            "supersede": {"deleted": [{"runtimeResourceId": "old"}]},
                        }
                    },
                ),
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "p",
                                "createStatus": "failed",
                                "errorMessage": "PIPE_003 name already exists",
                            }
                        ],
                        state="failed",
                    ),
                ),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        monkeypatch.setattr(_mod, "_JOB_POLL_INTERVAL_SECONDS", 0)
        with pytest.raises(RuntimeError, match="failed to hydrate"):
            handler(_event([_entry()]), None)

    def test_one_bad_entry_does_not_hide_the_others(self, monkeypatch) -> None:
        responses = _Responses(
            [
                (500, {"error": "boom"}),
                (200, {"data": {"action": "noop"}}),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        with pytest.raises(RuntimeError) as exc:
            handler(_event([_entry(), _entry(entry_id="default-audio-pipeline")]), None)
        # Both entries were attempted; only the first is in the failure report.
        assert len(responses.calls) == 2
        assert "default-video-pipeline" in str(exc.value)
        assert "default-audio-pipeline" not in str(exc.value)


class TestCfnResponseContract:
    def test_failure_reports_are_bounded_below_the_4096_cap(self, monkeypatch) -> None:
        responses = _Responses([(500, {"error": "x" * 500})] * 12)
        monkeypatch.setattr(_mod, "_signed_request", responses)
        entries = [_entry(entry_id=f"pipeline-{index}") for index in range(12)]
        with pytest.raises(RuntimeError) as exc:
            handler(_event(entries), None)
        assert len(str(exc.value).encode("utf-8")) < 4096
        assert "in CloudWatch" in str(exc.value)

    def test_delete_echoes_the_incoming_physical_id(self) -> None:
        """A Delete after a failed Create carries the framework-generated id;
        answering with the constant is an id change during deletion, which lands
        the stack in ROLLBACK_FAILED."""
        result = handler(
            _event([], request_type="Delete", physical_id="framework-generated-id"),
            None,
        )
        assert result["PhysicalResourceId"] == "framework-generated-id"

    def test_create_uses_the_stable_id(self, monkeypatch) -> None:
        responses = _Responses([(200, {"data": {"action": "noop"}})])
        monkeypatch.setattr(_mod, "_signed_request", responses)
        result = handler(_event([_entry()]), None)
        assert result["PhysicalResourceId"] == "instantiate-default-pipelines"

    def test_delete_is_a_noop(self) -> None:
        with patch.object(_mod, "_signed_request") as request:
            handler(_event([_entry()], request_type="Delete"), None)
            request.assert_not_called()

    def test_empty_entries_fail_rather_than_silently_hydrating_nothing(self) -> None:
        with pytest.raises(RuntimeError, match="EntriesJson"):
            handler(_event([]), None)


class TestASupersededResourceStillTearingDown:
    """A supersede must not leave the tenant without the resource it replaced.

    `DELETE /pipelines/{id}` answers 202 with `status=DELETING` and async-invokes the
    teardown, so the row and its tenant-unique name survive until SFN, Lambdas, IAM and
    EventBridge rules are all destroyed. The re-import used to run immediately and collide
    with the corpse, and the collision was treated as fatal.

    Measured on a dev environment: eight of nine supersedes deleted the old pipeline and then failed
    `PIPE_003 Pipeline name 'X' already exists`, taking the tenant from 13 pipelines to 5 —
    no ingest for eight media types — until a later run recreated them.
    """

    def test_a_collision_after_a_supersede_is_retried_not_fatal(self, monkeypatch) -> None:
        responses = _Responses(
            [
                # supersede + import kicked off
                (200, {"data": {"action": "superseded", "job": {"jobId": "j-1"}}}),
                # the re-import collides: the old pipeline is still tearing down
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "p",
                                "errorCode": "PIPE_003",
                                "errorMessage": "Pipeline name 'Default-Video-Pipeline' already exists",
                            }
                        ],
                        state="failed",
                    ),
                ),
                # retried after the wait — now the name is free
                (200, {"data": {"action": "superseded", "job": {"jobId": "j-2"}}}),
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "p",
                                "createStatus": "created",
                                "runtimeResourceId": "pipe-new",
                            }
                        ]
                    ),
                ),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        monkeypatch.setattr(_mod, "_TEARDOWN_WAIT_SECONDS", 0)
        # Must NOT raise: the retry is the whole point.
        handler(_event([_entry()]), None)

    def test_it_gives_up_and_reports_rather_than_claiming_success(self, monkeypatch) -> None:
        # If the name never frees, the tenant IS missing a resource the deployment
        # promised. A silent success is how that goes unnoticed until somebody uploads a
        # file of that type.
        collide = (
            200,
            _settled_job(
                [
                    {
                        "resourceLogicalId": "p",
                        "errorCode": "PIPE_003",
                        "errorMessage": "Pipeline name 'X' already exists",
                    }
                ],
                state="failed",
            ),
        )
        kick = (200, {"data": {"action": "superseded", "job": {"jobId": "j"}}})
        responses = _Responses([kick, collide] * 12)
        monkeypatch.setattr(_mod, "_signed_request", responses)
        monkeypatch.setattr(_mod, "_TEARDOWN_WAIT_SECONDS", 0)
        monkeypatch.setattr(_mod, "_TEARDOWN_RETRIES", 2)
        with pytest.raises(RuntimeError) as caught:
            handler(_event([_entry()]), None)
        assert "still holds its name" in str(caught.value)
        assert "missing this resource" in str(caught.value)

    def test_one_wait_covers_every_entry_rather_than_one_each(self, monkeypatch) -> None:
        # The deletes are all issued in the first pass and tear down in parallel, so a
        # per-entry sleep would multiply the same wait by the entry count and blow the
        # Lambda's budget on an operation that needs a single pause.
        sleeps: list[float] = []
        monkeypatch.setattr(_mod.time, "sleep", lambda s: sleeps.append(s))
        kick = (200, {"data": {"action": "superseded", "job": {"jobId": "j"}}})
        collide = (
            200,
            _settled_job(
                [
                    {
                        "resourceLogicalId": "p",
                        "errorCode": "PIPE_003",
                        "errorMessage": "already exists",
                    }
                ],
                state="failed",
            ),
        )
        good = (
            200,
            _settled_job(
                [{"resourceLogicalId": "p", "createStatus": "created", "runtimeResourceId": "r"}]
            ),
        )
        # three entries all collide, then all succeed on the retry pass
        responses = _Responses([kick, collide] * 3 + [kick, good] * 3)
        monkeypatch.setattr(_mod, "_signed_request", responses)
        handler(_event([_entry(entry_id="a"), _entry(entry_id="b"), _entry(entry_id="c")]), None)
        assert len(sleeps) == 1, f"slept {len(sleeps)} times for 3 entries: {sleeps}"

    def test_a_genuine_failure_is_still_fatal_immediately(self, monkeypatch) -> None:
        # Only a name-still-held collision is retryable. Anything else must fail on the
        # first pass, without spending the teardown budget on it.
        sleeps: list[float] = []
        monkeypatch.setattr(_mod.time, "sleep", lambda s: sleeps.append(s))
        responses = _Responses(
            [
                (200, {"data": {"action": "superseded", "job": {"jobId": "j"}}}),
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "p",
                                "errorCode": "TEMPLATE-004",
                                "errorMessage": "the manifest is not valid",
                            }
                        ],
                        state="failed",
                    ),
                ),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        with pytest.raises(RuntimeError) as caught:
            handler(_event([_entry()]), None)
        # `_await_job` reports the destination's message, not its code.
        assert "the manifest is not valid" in str(caught.value)
        assert sleeps == [], "a genuine failure must not wait for a teardown"

    def test_a_fresh_import_collision_is_still_an_idempotent_skip(self, monkeypatch) -> None:
        # `action == "imported"` (no supersede) keeps its allow_existing behaviour: the
        # collision there is content predating lineage, not a teardown.
        responses = _Responses(
            [
                (200, {"data": {"action": "imported", "job": {"jobId": "j"}}}),
                (
                    200,
                    _settled_job(
                        [
                            {
                                "resourceLogicalId": "p",
                                "errorCode": "PIPE_003",
                                "errorMessage": "already exists",
                            }
                        ],
                        state="failed",
                    ),
                ),
            ]
        )
        monkeypatch.setattr(_mod, "_signed_request", responses)
        handler(_event([_entry()]), None)

    def test_the_collision_detector_reads_code_and_message(self) -> None:
        assert _mod._is_name_still_held("PIPE_003: nope")
        assert _mod._is_name_still_held("Pipeline name 'X' already exists")
        assert not _mod._is_name_still_held("TEMPLATE-004: the manifest is not valid")
        assert not _mod._is_name_still_held("")
