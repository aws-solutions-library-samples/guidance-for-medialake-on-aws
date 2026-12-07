"""Platform console constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Platform Console / Service Health Constants
# =============================================================================


class PlatformConsole:
    """Platform service console (Service Health & Console) constants."""

    # Root API resource path (the platform-ops API Lambda owns ``/platform``).
    RESOURCE_PATH = "platform"

    # EventBridge audit source + detail-type for console command execution.
    EVENT_SOURCE = "media-lake.platform"
    EVENT_TYPE_COMMAND = "ServiceConsoleCommandExecuted"

    # Environment variable name that gates mutating console commands. The
    # console execution role is provisioned read-only by default; enabling
    # mutations requires widening IAM/FGAC AND setting this to "true".
    ENV_ALLOW_MUTATIONS = "PLATFORM_CONSOLE_ALLOW_MUTATIONS"

    class SSMPaths:
        """SSM parameter paths for platform console resources."""

        @staticmethod
        def console_role_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the platform console execution role ARN."""
            return f"/{resource_prefix}/{environment}/platform/console-role-arn"


class PlatformCost:
    """Cost reconciliation constants — the policy the reconciler runs under.

    Every value here is deliberately *not* a literal inside the Lambda. Settlement
    behaviour is an account fact, drift tolerance is an operator's appetite for
    noise, and which AWS service backs model inference is a deployment fact. A
    hardcoded service name would silently reconcile against the wrong bill if it
    ever changed; a hardcoded tolerance could not be widened during an incident
    without a code deploy.

    None of these are prices. No rate, no per-token cost and no currency amount
    appears anywhere in this codebase — rates are fetched at runtime from the
    domain that owns them.
    """

    #: CloudWatch namespace the reconciler publishes into. Must match the
    #: ``POWERTOOLS_METRICS_NAMESPACE`` the Lambda runs with, or the alarms below
    #: watch metrics nothing writes — an alarm that can never fire.
    METRIC_NAMESPACE = "MediaLake/PlatformOps"

    #: Whole days of settlement lag before a window is treated as final. AWS cost
    #: for an in-progress day keeps growing for hours after the day ends, so
    #: reconciling too early manufactures drift that resolves itself overnight.
    #: Two days is the smallest value that has been stable in practice; ``1``
    #: reconciles yesterday and is more likely to catch an unfinalised figure.
    SETTLEMENT_DAYS = 2

    #: Length of the reconciled window, in days. One day keeps the comparison
    #: sharp: a week-long window would let a single bad day hide inside six good
    #: ones and still land inside tolerance.
    WINDOW_DAYS = 1

    #: Fraction of the bill the computed total may differ by before the drift is
    #: actionable. A string because it is parsed as ``Decimal`` — passing it
    #: through ``float`` would put binary rounding into the threshold that decides
    #: whether money is wrong.
    DRIFT_TOLERANCE = "0.05"

    #: The Cost Explorer ``SERVICE`` dimension value to compare against. This is
    #: the human-readable service name, not the billing code — Cost Explorer
    #: matches "Amazon Bedrock", not "AmazonBedrock".
    BILLED_SERVICE = "Amazon Bedrock"

    #: Optional ``Key=Value`` cost allocation tag scoping the bill to this
    #: deployment. Empty by default because activating a tag is an account-level
    #: Billing action that a stack cannot perform, and it takes up to 24 hours to
    #: appear. While empty the reconciler runs at ACCOUNT scope and only alarms on
    #: computing MORE than the account was billed — the direction that is always a
    #: defect. Set it once the tag is active to get both directions.
    COST_ALLOCATION_TAG = ""

    #: Powertools always attaches ``service`` as a default dimension, and a
    #: CloudWatch alarm matches an EXACT dimension set — an alarm declared without
    #: dimensions does not match a metric published with one. So the alarms below
    #: must name this, and the function must be named this. Verified against a live
    #: invocation: the published dimension value is exactly this string.
    FUNCTION_NAME = "cost-reconciler"

    #: Hour (UTC) the reconciliation runs. Late enough that the settled
    #: window is comfortably closed, and not on the hour boundary every other
    #: scheduled job in the account uses. Also the ANCHOR for the repeat below.
    SCHEDULE_HOUR_UTC = 5

    #: Hours between runs, anchored on ``SCHEDULE_HOUR_UTC``. Every run reconciles
    #: the SAME settled window (``today - SETTLEMENT_DAYS``), so repeating does not
    #: make the reconciled DAY fresher — it makes the published VERDICT fresher,
    #: which is what the dashboard's lookback and the staleness alarm read, and it
    #: means a single failed run no longer leaves a day with no verdict at all.
    #: Cheap by design: one Cost Explorer request plus one Athena scan per run.
    SCHEDULE_INTERVAL_HOURS = 6

    #: Evaluation period for both alarms. ONE DAY IS THE CEILING: a CloudWatch
    #: alarm period cannot exceed 86,400 seconds, and a longer value is accepted by
    #: CloudFormation while the alarm then never receives a datapoint. Observed
    #: exactly that — a 48-hour period left the staleness alarm reporting "no
    #: datapoints received" while the metric plainly had them.
    ALARM_PERIOD_HOURS = 24

    #: A single day's drift is enough to act on, so one period.
    DRIFT_EVALUATION_PERIODS = 1

    #: The staleness alarm uses a SHORTER period than the daily schedule, and that
    #: is deliberate. With a 24-hour period CloudWatch only evaluates COMPLETE
    #: periods, so a freshly deployed reconciler sits in ALARM for up to two days
    #: before its first run can land in a closed period — a guaranteed false page
    #: after every deploy, which is the fastest way to get the alarm muted.
    #:
    #: At six hours the window still spans 48 hours (8 x 6h) but recovery is
    #: visible within one period of a successful run. The arithmetic works because
    #: EVERY period must breach: a daily run leaves 3 of every 4 periods empty and
    #: those count as breaching, so ``datapoints_to_alarm`` equals
    #: ``evaluation_periods`` and a SINGLE run anywhere in 48 hours is enough to
    #: hold the alarm off.
    STALENESS_PERIOD_HOURS = 6
    STALENESS_EVALUATION_PERIODS = 8
