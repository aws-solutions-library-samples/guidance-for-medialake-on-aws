"""What AWS actually billed, from Cost Explorer.

WHY COST EXPLORER AND NOT A CUR EXPORT
--------------------------------------
The higher-fidelity source is a Cost and Usage Report: line-item granularity,
resource ids, every cost allocation tag. It is also a prerequisite this code
cannot satisfy on its own. A CUR export is created only in ``us-east-1``, is an
account-level singleton, generally requires the management account (a member
account can export only if the payer has enabled linked-account reports), takes up
to 24 hours to first deliver, and then needs a Glue catalog and partitions before
a single query runs. For a solution that is deployed into accounts we do not
control, making reconciliation depend on all of that means reconciliation is off
in most installations — which is the same as not having it.

``GetCostAndUsage`` needs no export. It works in a member account, returns the
same authoritative unblended cost, and offers the two groupings this comparison
actually uses: service and cost allocation tag. What it gives up is line-item
detail, and this reconciler does not need line items — it compares one total
against one total. Two costs worth stating plainly: each request is billed (about
$0.01), which is why this runs on a daily schedule and not on a dashboard load;
and Cost Explorer must be enabled on the account once, which is a one-click
account action rather than a data pipeline.

:class:`BilledSpendSource` is a Protocol so a CUR-backed implementation can be
dropped in later without the reconciler changing. That is the whole reason the
port exists.

WHY AN ESTIMATED PERIOD IS STILL COMPARED
-----------------------------------------
Cost Explorer flags a period ``Estimated`` until AWS finalises it, and the obvious
reading — "an estimate is not worth comparing against" — is wrong here in a way
that a live call revealed and a unit test never would. The flag tracks MONTH-LEVEL
INVOICE finalisation, not per-day usage completeness: in a real account every day
of the current month comes back ``Estimated: true``, including days more than a
week old, while every day of a closed month comes back ``false``. Treating
estimated as absent therefore suppresses the drift figure for the entire current
month and leaves a "daily" reconciler reporting only on last month.

So the settlement lag is the real guard against comparing a partial day, and it is
the only one needed. The flag is carried through to :attr:`BilledSpend.estimated`
and into the reconciler's log line, so a reader knows the figure is pre-invoice and
may still move for credits or tax at month close — a shift of that size does not
explain a large drift, and a small one is what the tolerance is for.

What IS treated as absent is a genuinely unusable answer: no periods at all, no
cost metric in any period, or an API error. Each of those means "no number", and
calling any of them zero would report 100% drift on the first run after a deploy
and teach someone to mute the alarm.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain.cost_reconciliation import ReconciliationScope, SpendWindow

logger = Logger(child=True)

#: Cost Explorer has a single global endpoint. A client built for the Lambda's own
#: region fails outright anywhere else, so the region is pinned rather than
#: inherited.
_CE_REGION = "us-east-1"

#: The metric to compare against. Unblended cost is what the account is actually
#: charged; amortized would spread reservation and Savings Plan commitments across
#: the period, which is the right lens for a finance report and the wrong one for
#: "did our per-unit arithmetic match the charge for this usage".
_COST_METRIC = "UnblendedCost"


@dataclass(frozen=True, slots=True)
class BilledSpend:
    """A billed total for one window, or the explicit absence of one.

    ``amount`` is ``None`` when Cost Explorer returned nothing usable — no
    periods, no metric, or an API error. That is deliberately distinct from
    ``Decimal(0)``, which means the account genuinely spent nothing.

    ``estimated`` is reported, not acted on: it means AWS has not closed the
    month's invoice yet, which is true of every day in the current month. See the
    module docstring.
    """

    amount: Decimal | None
    currency: str
    scope: ReconciliationScope
    estimated: bool = False
    reason: str = ""


class BilledSpendSource(Protocol):
    """Where the authoritative billed figure comes from."""

    def fetch(self, window: SpendWindow, *, service: str) -> BilledSpend: ...


class CostExplorerBilledSpend:
    """``ce:GetCostAndUsage`` for one service over one window.

    Args:
        cost_allocation_tag: Optional ``Key=Value`` cost allocation tag that
            scopes the query to this deployment's own resources. When set, the
            result is :attr:`ReconciliationScope.TAGGED` and drift is meaningful
            in both directions; when unset it is ``ACCOUNT`` scope and only
            over-computation is conclusive. The tag must be activated in Billing
            before it appears here — an inactive tag matches nothing, which is why
            an empty tagged result is reported as absent rather than as zero.
        client: Injected for tests; a real client is built lazily so importing
            this module needs no credentials.
    """

    def __init__(
        self,
        *,
        cost_allocation_tag: str | None = None,
        client: Any | None = None,
    ) -> None:
        self._tag = cost_allocation_tag or None
        if self._tag:
            key, separator, value = self._tag.partition("=")
            if not separator or not key or not value:
                # A key alone (``COST_ALLOCATION_TAG=Project``) partitions to an
                # empty value and sends ``Values: []`` — a filter that matches no
                # resources — while the result is still reported as TAGGED scope,
                # so Reconciliation.is_actionable alarms in BOTH directions on a
                # query that never had a chance. Rejected here so the
                # misconfiguration is visible at construction instead of arriving
                # as inexplicable drift.
                raise ValueError(
                    "cost_allocation_tag must be 'Key=Value'; a key alone matches no "
                    f"resources and would still be reported as tagged scope, got "
                    f"{self._tag!r}"
                )
        self._client = client

    def fetch(self, window: SpendWindow, *, service: str) -> BilledSpend:
        scope = ReconciliationScope.TAGGED if self._tag else ReconciliationScope.ACCOUNT
        start, end = window.as_iso()
        try:
            response = self._ce().get_cost_and_usage(
                TimePeriod={"Start": start, "End": end},
                Granularity="DAILY",
                Metrics=[_COST_METRIC],
                Filter=self._filter(service),
            )
        except Exception as exc:
            # A billing API that is throttled, not enabled, or denied is an
            # operational fault, not a pricing defect. Returning absence keeps it
            # out of the drift alarm while still surfacing the reason.
            logger.warning(
                "Cost Explorer query failed; billed spend unavailable",
                extra={"error": str(exc), "window_start": start, "window_end": end},
            )
            return BilledSpend(None, "USD", scope, reason=f"cost explorer error: {exc}")

        return self._total(response, scope)

    # -- internals ---------------------------------------------------------

    def _filter(self, service: str) -> dict[str, Any]:
        """Service filter, ANDed with the cost allocation tag when present."""
        service_filter = {"Dimensions": {"Key": "SERVICE", "Values": [service]}}
        if not self._tag:
            return service_filter
        # Shape validated in __init__, so both halves are non-empty here.
        key, _, value = self._tag.partition("=")
        return {
            "And": [
                service_filter,
                {"Tags": {"Key": key, "Values": [value]}},
            ]
        }

    def _total(self, response: dict[str, Any], scope: ReconciliationScope) -> BilledSpend:
        periods = response.get("ResultsByTime") or []
        if not periods:
            # No rows at all means the query resolved to nothing — an unactivated
            # tag, a service name that does not match, or a window before the
            # account had data. None of those are "spent nothing".
            return BilledSpend(None, "USD", scope, reason="no periods returned")

        if any(period.get("Estimated") for period in periods):
            # Reported, not acted on. Every day of the current month is flagged
            # estimated, so refusing to compare here would mean never comparing.
            estimated = True
            reason = "pre-invoice figure; may move for credits or tax at month close"
        else:
            estimated = False
            reason = ""

        total = Decimal(0)
        currency = ""
        saw_metric = False
        for period in periods:
            metric = (period.get("Total") or {}).get(_COST_METRIC)
            if not metric or metric.get("Amount") is None:
                continue
            unit = str(metric.get("Unit") or "").strip() or "USD"
            if currency and unit.upper() != currency.upper():
                # Refused rather than blended. Overwriting `currency` per period
                # summed every amount into one total and labelled it with
                # whichever period came last, so a window that straddled a billing
                # currency change reported a figure in neither currency. The
                # reconciler compares this against computed spend, so a wrong
                # label is a wrong verdict.
                logger.error(
                    "Cost Explorer returned mixed currencies for one window; refusing to blend",
                    extra={"first_currency": currency, "conflicting_currency": unit},
                )
                return BilledSpend(
                    None,
                    currency,
                    scope,
                    estimated=estimated,
                    reason=f"mixed currencies in one window: {currency} and {unit}",
                )
            try:
                # A string, so it never passes through float on the way in.
                amount = Decimal(str(metric["Amount"]))
            except InvalidOperation:
                logger.warning(
                    "Ignoring unparseable billed amount from Cost Explorer",
                    extra={"amount": metric.get("Amount")},
                )
                continue
            total += amount
            currency = currency or unit
            saw_metric = True

        if not saw_metric:
            return BilledSpend(
                None,
                currency or "USD",
                scope,
                estimated=estimated,
                reason="no cost metric in any period",
            )
        return BilledSpend(total, currency or "USD", scope, estimated=estimated, reason=reason)

    def _ce(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("ce", region_name=_CE_REGION)
        return self._client


def billed_spend_source_from_env() -> CostExplorerBilledSpend:
    """Build the source from configuration. No pricing or service name inline.

    ``COST_ALLOCATION_TAG`` is optional precisely because activating one is an
    account action. Without it reconciliation still runs, at account scope, and
    :meth:`Reconciliation.is_actionable` narrows what it alarms on.
    """
    return CostExplorerBilledSpend(
        cost_allocation_tag=os.environ.get("COST_ALLOCATION_TAG") or None
    )
