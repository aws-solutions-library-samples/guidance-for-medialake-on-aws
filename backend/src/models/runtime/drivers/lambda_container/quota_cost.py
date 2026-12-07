"""The ``lambda-container`` quota and cost adapter.

* Quota: the account's **unreserved** concurrency (``GetAccountSettings``). A function
  that reserves N needs N, and Lambda keeps at least 100 unreserved, so N is checked
  against ``unreserved - 100``; one without a reservation needs 1 of the unreserved pool.
* Cost: a function costs nothing while idle, so ``fixed_per_month`` is 0. The per-run
  price depends on duration, which only the invocation's ``REPORT`` line knows, so it is
  left unknown here and priced per call by the Models Service.
* Latency: ``unknown`` until gate measurements exist.

Read-only; an unreadable quota is ``ok=None``, never a refusal.
"""

from __future__ import annotations

from collections.abc import Callable

from botocore.exceptions import BotoCoreError, ClientError

from ..base import CostEstimate, Location, Plan, Preflight, QuotaCheck, QuotaCostAdapter
from .clients import LambdaClients, call_with_retry

__all__ = ["QUOTA_NAME", "QUOTA_SERVICE", "RESERVED_FLOOR", "LambdaQuotaCost"]

QUOTA_SERVICE = "lambda"
QUOTA_NAME = "UnreservedConcurrentExecutions"
#: Lambda refuses a reservation that leaves fewer than this many unreserved.
RESERVED_FLOOR = 100


class LambdaQuotaCost(QuotaCostAdapter):
    def __init__(self, clients: LambdaClients, *, sleep: Callable[[int], None]) -> None:
        self.clients = clients
        self._sleep = sleep

    def preflight(self, location: Location, plan: Plan) -> Preflight:
        del location
        checks: list[QuotaCheck] = []
        try:
            limits = call_with_retry(self.clients.lambda_.get_account_settings, sleep=self._sleep)
            unreserved: int | None = int(limits["AccountLimit"]["UnreservedConcurrentExecutions"])
        except (ClientError, BotoCoreError, KeyError, TypeError, ValueError):
            unreserved = None
        for request in plan.quota_requests:
            reserving = request.quota.endswith(":reserved")
            available = None
            if unreserved is not None:
                available = max(unreserved - RESERVED_FLOOR, 0) if reserving else unreserved
            checks.append(
                QuotaCheck(
                    service=request.service,
                    quota=request.quota,
                    required=request.amount,
                    available=available,
                    ok=None if available is None else request.amount <= available,
                )
            )
        return Preflight(
            quota_checks=checks, cost=CostEstimate(fixed_per_month=0.0), latency="unknown"
        )
