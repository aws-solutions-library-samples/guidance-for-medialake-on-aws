"""Scheduled hydration reconciliation sweep — remediation, on a timer.

    EventBridge rule (rate) → this handler → ``POST /templates/hydrate`` per entry

The AC splits hydration's last clause in two: **detection = alarm, remediation =
sweep**. The alarm (``handler.emit_failure_count`` + the CloudWatch alarm in
``PipelineHydrationStack``) says something is wrong. This says what to do about
it, by doing the one thing that fixes it: re-running hydration.

**It lives in the custom resource's own asset directory on purpose.** Everything
it needs already exists there and is already exercised at deploy — the SigV4
client, the ``pipeline-hydration`` service identity, the reconcile loop, the
teardown-collision retry, the bounded failure report and the health metric. A
sweep with its own copy of that would be a second hydration mechanism whose drift
from the first nothing would detect, and the second copy is exactly where a
private installer identity would grow. There is one asset, two handlers, and the
sweep provably calls the same route the deploy calls (the Templates
service's ``hydration.py`` is the only module allowed to construct the system
installer actor, and calling the route is how everything else borrows that
authority — the spelling of that constructor deliberately appears nowhere here,
because a source scan for it is what holds the rule).

**"Verifies seed presence per tenant" is the hydrate call itself.** The route is
idempotent per ``(tenant, entry, version)``: it reads the tenant's imported-entry
aggregate and answers ``noop`` when the entry is live at the declared version,
re-imports when it is not, and republishes when the destination version-bumps in
place. Verification and remediation are therefore one call, not a check followed
by a fix that could disagree with it.

One honest qualification the AC's wording invites: for a **platform** artifact
there is nothing per-tenant to verify. An entity-view seed lives once in
``TENANT#SYSTEM`` and every tenant resolves it at rung 2. The per-tenant check is
real for the pipelines, prompts and starter packs, which are instantiated per
tenant. This sweep is written generically over the entry list — each entry carries
its own tenant — so it does the right thing for both classes without either being
a special case.

"""

import json
import logging
import time

from handler import (
    _TEARDOWN_RETRIES,
    _TEARDOWN_WAIT_SECONDS,
    _bounded_failure_report,
    _capture_log_context,
    _ident,
    _reconcile,
    emit_failure_count,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def handler(event: dict, context: object) -> dict:
    """Reconcile every entry in the rule's input. Returns a per-entry summary.

    The entry list rides the EventBridge rule's own ``Input``, generated at synth
    from the same ``PlatformTemplateSeeder.hydration_entries`` the deploy-time
    custom resource uses — so the two cannot disagree about what the deployment
    promises, and neither a 4 KB environment-variable budget nor an SSM parameter
    sits between them.

    A failure is **reported and metered, never raised**: a scheduled Lambda that
    throws is retried by nobody in a way that helps, and the alarm is the channel
    that reaches a human. The next sweep tries again.
    """
    entries: list[dict] = list(event.get("entries") or [])
    # Shares the deploy-time handler's log-pointer machinery, so a sweep failure names
    # its own stream too. The sweep runs unattended on a 6-hour rate, so "which of the
    # 4-per-day invocations was this" is the whole question when reading it back.
    _capture_log_context(context)
    if not entries:
        # A sweep with nothing to sweep is a FAILURE, not health.
        #
        # The entry list rides the rule's own `Input`, generated at synth from
        # `PlatformTemplateSeeder.hydration_entries` — so an empty one does not mean
        # "the deployment hydrates nothing", it means the rule was synthesised wrong
        # or the payload shape drifted. That is precisely the condition this sweep
        # exists to surface, and it is the one condition under which the sweep
        # cannot surface anything else.
        #
        # Publishing 0 here — the healthy value — made the alarm read clean forever
        # in exactly that case: the reconciliation never ran, nothing reported, and
        # `TreatMissingData.BREACHING` was satisfied by a metric that said "fine".
        # The deploy-time handler treats the identical condition as fatal
        # (`handler.py`: `raise RuntimeError("EntriesJson property is empty …")`),
        # which is the right instinct; this had inverted it.
        #
        # Metered rather than raised, like every other failure here: a scheduled
        # Lambda that throws is retried by nobody in a way that helps, and the alarm
        # is the channel that reaches a human.
        logger.error(
            "Sweep invoked with no entries — the rule input is empty, so nothing "
            "was verified. Reporting a failure: an empty sweep cannot be "
            "distinguished from a clean one by any later observation."
        )
        emit_failure_count(1)
        return {"reconciled": 0, "failures": ["sweep invoked with no entries"]}

    logger.info("Reconciliation sweep starting over %d entr(ies)", len(entries))
    failures, pending_teardown = _reconcile(entries)

    # Same single shared wait the deploy uses: the deletes of a supersede are all
    # issued in the first pass and tear down in parallel, so one pause covers every
    # one of them. Sleeping per entry would multiply one wait by the entry count.
    for attempt in range(1, _TEARDOWN_RETRIES + 1):
        if not pending_teardown:
            break
        logger.info(
            "Waiting %ss for %d superseded resource(s) to finish tearing down (attempt %d/%d)",
            _TEARDOWN_WAIT_SECONDS,
            len(pending_teardown),
            attempt,
            _TEARDOWN_RETRIES,
        )
        time.sleep(_TEARDOWN_WAIT_SECONDS)
        retry_failures, pending_teardown = _reconcile(pending_teardown)
        failures.extend(retry_failures)

    for entry in pending_teardown:
        failures.append(
            f"{_ident(entry)}: the superseded resource still holds its name after "
            f"{_TEARDOWN_RETRIES * _TEARDOWN_WAIT_SECONDS}s of teardown"
        )

    emit_failure_count(len(failures))

    if failures:
        report = _bounded_failure_report("entr(ies) failed to reconcile", failures)
        logger.error("Reconciliation sweep finished with failures: %s", report)
        return {"reconciled": len(entries), "failures": failures}

    logger.info("Reconciliation sweep reconciled %d entr(ies) with no failures", len(entries))
    return {"reconciled": len(entries), "failures": []}


def _entries_from_json(raw: str) -> list[dict]:
    """Parse an entries payload. Kept for operators invoking this by hand."""
    return list(json.loads(raw or "[]"))
