"""No new direct EventBridge→Lambda target without a durability decision.

The Durable Event Handoff design
found that a bare ``targets.LambdaFunction`` on a bus rule has TWO independent
loss points — EventBridge could not invoke the function, and the function was
invoked and then failed — and that the platform's failed-message inbox cannot
replay the second kind at all. The standard for a consumer whose events must
not be lost is ``constructs.data.BufferedSubscription`` (rule → ManagedQueue →
Lambda with partial-batch reporting); notifications is the reference.

Not every direct target needs that. Schedules, sweepers and best-effort
projections are fine as they are. So this is a RATCHET, not a ban: the baseline
below is the count of direct Lambda targets per file at the time the standard
landed, and the test fails when a file GROWS past it. Adding a target means
either using ``BufferedSubscription`` (count stays flat) or raising the
baseline here with a one-line reason — a decision written down, not a default
nobody chose. Lowering a number when a file migrates is expected and welcome.

Counted with ``ast`` rather than a regex so a mention in a comment or docstring
is not a target.
"""

from __future__ import annotations

import ast
from pathlib import Path

INFRA_ROOT = Path(__file__).resolve().parent.parent

#: ``relative/path.py`` → allowed number of direct ``targets.LambdaFunction`` /
#: ``events_targets.LambdaFunction`` calls. Baseline taken 2026-11-06, after the
#: nine notification consumers moved to ``BufferedSubscription``.
BASELINE: dict[str, int] = {
    "constructs/compute/lambda_eventbridge.py": 2,
    # +1 (1): ``_scheduled``, one call site for three SCHEDULES (expiry job, pricing
    # worker, deployment health). A schedule loses nothing by being direct (the next
    # tick retries). The agents event consumers (tenant deletion, prompt events) are
    # buffered (rule -> ManagedQueue -> Lambda, partial-batch reporting).
    "constructs/domain/agents_fabric_workers.py": 1,
    "constructs/domain/agents_service.py": 2,
    "constructs/domain/async_job_infra.py": 1,
    # -2 (2): the two ``update_index_mapping`` targets went with the worker when the
    # legacy schema model was removed.
    "constructs/domain/index_service.py": 2,
    # +2 (2): the content-index router target (shared by the tenant and block-publish
    # rules) and the sweep schedule. The router only re-sends into a FIFO ManagedQueue
    # with its own DLQ, the rule target has a ManagedDeadLetterQueue, and convergence is
    # the guarantee: a trigger lost before the router is healed by the next 15-minute
    # sweep (schema single-version Phase D).
    "constructs/domain/content_index_reconcile.py": 2,
    # +1 (2): the token refresh scheduler, a SCHEDULE every 5 minutes. A tick lost or
    # failed is replaced by the next one, and a refresh that runs late still lands
    # inside the token's lifetime (it queues from 10 minutes before expiry).
    "constructs/domain/integration_service.py": 2,
    # +1 (6): the runtime-model status sync (ModelDeploymentStatusChanged -> catalog
    # sync). Best effort: the nightly catalog sync rebuilds the same rows.
    "constructs/domain/models_service.py": 6,
    # Runtime models (runtime-models-huggingface): the locations tick (a SCHEDULE) and the
    # signed-status verifier. Locations re-send status on every tick, so a lost status
    # event is replaced by the next one.
    "constructs/domain/model_locations_home.py": 2,
    "constructs/domain/permissions_service.py": 2,
    # +1 (1): the daily purge of archived prompts past their restore window, a
    # SCHEDULE. A schedule loses nothing by being direct: the next tick purges whatever
    # the missed one would have, and the rows wait in DynamoDB until then.
    "constructs/domain/prompts_service.py": 1,
    "constructs/domain/satellite_support.py": 1,
    "constructs/domain/teams_service.py": 1,
    # 3: the download sweep, the storage-root reconciler (a daily SCHEDULE: the next tick
    # retries, and reads repair a missing root on demand) and the storage-tier sweep, a
    # 15-minute SCHEDULE: every open request is re-read on each tick, so a missed tick costs
    # nothing.
    "stacks/asset_service_stack.py": 3,
    # +1 (1): ``EventOutbox``'s sweep, a 1-minute SCHEDULE shared by every domain's
    # outbox (assets, connectors). A schedule loses nothing by being direct (the next
    # tick retries, and the outbox keeps every unpublished row).
    "constructs/data/event_outbox.py": 1,
    # audit: 1 — the erasure-cascade rule target. The daily purge schedule target was
    # removed when the audit table moved to its native TTL (activity rebuild).
    "stacks/audit_service_stack.py": 1,
    # collections_service_stack: 0 — every consumer is a BufferedSubscription or a queue
    # behind the Scheduler group (the rule evaluator and its schedule were removed).
    # +1 (7): the stored-voiceprint erasure route (EntityDeleted and
    # VoiceprintPurgeRequested into the identity erasure worker), the same direct
    # target with retries and a dead-letter queue as the face-index erasure routes
    # beside it. A failed delivery lands in that DLQ.
    # +1 (7): the Activity relay sweeper — a 5-minute SCHEDULE that delivers entity
    # Activity the stream path has not. A schedule loses nothing by being direct (the
    # next tick retries); the pending rows stay in DynamoDB until delivered.
    # +2 (9): ``_schedule``, one call site for two SCHEDULES (purge job resumer,
    # Trash sweeper); and the EntityPurged → Activity-document delete, with retries
    # and a DLQ (the delete is idempotent and the dead-lettered event replays it).
    # +1 (10): the daily count-drift check, a SCHEDULE that samples and reports. A missed
    # run loses nothing (the next one samples again) and the target has a DLQ.
    # +1 (11): the entities API keep-warm, a 4-minute SCHEDULE. A missed tick costs one
    # slow graph read and nothing else, so it is not retried; it has a DLQ like every rule.
    # 12 after the fifth main sync: main's 11 plus the voiceprint erasure route.
    # +1 (13): the voice-registry asset purge (AssetPermanentlyDeleted into the identity
    # erasure worker), the same direct target with retries and a dead-letter queue as the
    # voiceprint erasure route beside it. The drop is idempotent and a dead-lettered
    # event replays it.
    # +1 (14): the identity-review apply route (ReviewDecisionSubmitted for
    # ``identity.proposal`` into the review-apply worker, person-faces), with
    # retries and a dead-letter queue. The apply re-reads the signed proposal, so a
    # dead-lettered decision replays safely.
    # +1 (15): the tenant face-switch purge route (FacePurgeRequested into the identity
    # erasure worker, person-faces), the same direct target with retries and a
    # dead-letter queue as the voiceprint purge route beside it. The delete is
    # idempotent and a dead-lettered event replays it.
    "stacks/entity_service_stack.py": 15,
    "stacks/pipeline_hydration_stack.py": 1,
    # +1 (7): the batch-settlement sweep — a 5-minute SCHEDULE that re-checks open
    # batches the event path may have missed. A schedule loses nothing by being direct
    # (the next tick retries); the BatchSettled event path itself is buffered
    # (rule -> ManagedQueue -> Lambda, partial-batch reporting).
    # +1 (8): the pipeline-state erasure subscriber (TenantDeletionRequested), the
    # shape of every other domain's tenant-erasure subscriber: a direct target with
    # retries and a dead-letter queue.
    "stacks/pipelines_service_stack.py": 8,
    "stacks/platform_console_service_stack.py": 1,
    "stacks/search_service_stack.py": 1,
    "stacks/templates_service_stack.py": 2,
    "stacks/users_service_stack.py": 1,
    # Runtime models: the reconcile and platform-models SCHEDULES; SageMaker endpoint
    # state changes (an AWS service event; the reconcile job's ready probes and
    # deadlines settle a Deployment whose event was lost); and location-change replans
    # (a stale plan is re-planned when it is applied).
    "stacks/model_runtime_stack.py": 4,
    # notifications: 0 — every consumer is a BufferedSubscription.
    # connector_service_stack: 0 — the cut-store purge is a BufferedSubscription.
}

_TARGET_MODULES = {"targets", "events_targets"}


def _direct_lambda_targets() -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in sorted(INFRA_ROOT.rglob("*.py")):
        if ".venv" in path.parts or "tests" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue
        if path.relative_to(INFRA_ROOT).as_posix() == "constructs/data/app_bus.py":
            continue  # the helper's own classic() builds the target it was given
        n = 0
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and (
                    (
                        node.func.attr == "LambdaFunction"
                        and ast.unparse(node.func.value) in _TARGET_MODULES
                    )
                    # app_bus_rule's target spec: a direct Lambda consumer either way
                    # (a classic rule target, or an EventsV2 EVENT-invoke subscriber).
                    or (
                        node.func.attr == "function"
                        and ast.unparse(node.func.value) == "AppBusTarget"
                    )
                )
            ):
                n += 1
        if n:
            counts[str(path.relative_to(INFRA_ROOT))] = n
    return counts


def test_no_file_adds_a_direct_lambda_target_without_a_decision():
    actual = _direct_lambda_targets()
    grew = {f: (BASELINE.get(f, 0), n) for f, n in actual.items() if n > BASELINE.get(f, 0)}
    assert not grew, (
        "New direct EventBridge->Lambda target(s) (file: baseline -> now): "
        + ", ".join(f"{f}: {b} -> {n}" for f, (b, n) in sorted(grew.items()))
        + ". A consumer whose events must not be lost should use "
        "constructs.data.BufferedSubscription. If a bare target is the right call "
        "(schedule, sweeper, best-effort), raise BASELINE for that file with a reason."
    )


def test_notifications_has_no_direct_lambda_targets():
    """The reference implementation must stay the reference."""
    actual = _direct_lambda_targets()
    assert "stacks/notifications_stack.py" not in actual, actual.get(
        "stacks/notifications_stack.py"
    )


def test_baseline_is_not_stale():
    """A file that migrated should have its number LOWERED, so the ratchet keeps teeth."""
    actual = _direct_lambda_targets()
    stale = {f: (b, actual.get(f, 0)) for f, b in BASELINE.items() if actual.get(f, 0) < b}
    assert not stale, (
        "BASELINE is higher than reality for: "
        + ", ".join(f"{f}: {b} -> {n}" for f, (b, n) in sorted(stale.items()))
        + ". Lower those numbers so the ratchet cannot silently absorb a new target."
    )


def test_the_scanner_sees_the_targets_it_guards():
    # 47: main's 48 (with the outbox sweep schedule in EventOutbox, 2026-11-14) less the
    # asset-service upload-cleanup schedule the live-source line retired. +2 (49): the
    # voiceprint and pipeline-state erasure subscribers.
    # 47: main's 46 plus the agents schedule helper (2026-11-10).
    # 48: plus the outbox sweep schedule in EventOutbox (2026-11-14).
    # 49: plus the assets storage-root reconcile schedule (2026-11-18).
    # 53: plus the entity Activity relay sweeper, the two entity purge schedules and the
    # entity count-drift check (feat/entity-provenance-everywhere).
    # 54: plus the entities API keep-warm schedule (feat/entity-provenance-everywhere).
    # 56: plus the runtime-model targets (models_service +1, model_locations_home 2,
    # model_runtime_stack 4) when main merged into feat/runtime-models-huggingface.
    # 61: main's 54 plus the 7 runtime-model targets.
    # 62: plus the assets storage-tier sweep schedule .
    # 64: the update-index-mapping targets are gone (schema single-version refactor).
    # 67 on main: the content-index router target and sweep, and the token refresh schedule.
    # 63: the Collections redesign removed the four collections targets (cleanup rule,
    # rule evaluator schedule and change rule, purge sweep schedule).
    # 64: plus the prompts purge schedule.
    # 63: the audit purge schedule target is gone (native DynamoDB TTL).
    assert sum(_direct_lambda_targets().values()) == sum(BASELINE.values()) == 63
