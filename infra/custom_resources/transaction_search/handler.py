"""CloudFormation Custom Resource: CloudWatch Transaction Search for the account and Region.

An ``AWS::Logs::Delivery`` to an X-Ray delivery destination (what
``aws_bedrockagentcore.Runtime(tracing_enabled=True)`` creates) fails unless the
account's X-Ray trace segment destination is ``CloudWatchLogs``. Turning that on
takes two steps (https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html):
a CloudWatch Logs resource policy that lets ``xray.amazonaws.com`` write to the
``aws/spans`` and ``/aws/application-signals/data`` log groups, then
``UpdateTraceSegmentDestination`` to ``CloudWatchLogs``.

Both are account-and-Region singletons shared with other environments and other
workloads, so this handler adopts what exists and only writes what is missing:

* Policy: any account-level policy, whatever its name, that already grants the
  write is adopted. A policy under our name that does not grant gets our
  statement appended. Otherwise our policy is created, unless the account is at
  the CloudWatch Logs limit of 10 account-level resource policies per Region,
  in which case it fails with a message that names the way out.
* Destination: ``CloudWatchLogs`` (ACTIVE or PENDING) is adopted; anything else
  is switched.
* A lost race with another environment deploying at the same time re-reads and
  adopts what the other one wrote.
* The indexing percentage is never touched, so an account that has one keeps it.

The switch is asynchronous: the destination reports ``PENDING`` until X-Ray has
moved over, and an ``AWS::Logs::Delivery`` created before it is ``ACTIVE`` fails
just as if it were never switched. So ``handler`` (the Provider's onEvent) only
writes, and ``is_complete`` (the Provider's isComplete, polled by the framework's
waiter state machine) reports done only once the destination is ``ACTIVE``. An
account that is already ``ACTIVE`` completes on the first poll, which the
framework makes straight after onEvent. A destination still ``PENDING`` after
``ACTIVE_WAIT_SECONDS`` fails the resource with a message that says so, never
SUCCESS.

Delete makes no AWS call, and the CDK resource is RETAIN as well: destroying an
environment must not switch Transaction Search off for everything else in the
account. For the same reason the policy is not registered with
``RuntimeResourceRegistry``: CloudFormation drives it through this custom
resource, and the deprovision sweeper deleting it is exactly what must not
happen.

The Provider framework answers CloudFormation, so failures raise.

Properties (all required):
    Account, Region, Partition: where the policy and destination live.
    PolicyName: the name our policy is created under.
    SpansLogGroup, ApplicationSignalsLogGroup: the two log groups X-Ray writes to.
    Revision: bump to re-run the handler.
"""

import fnmatch
import json
import logging
import os
import time

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

logs = boto3.client("logs")
xray = boto3.client("xray")

REQUIRED_PROPS = (
    "Account",
    "Region",
    "Partition",
    "PolicyName",
    "SpansLogGroup",
    "ApplicationSignalsLogGroup",
)
XRAY_PRINCIPAL = "xray.amazonaws.com"
DESTINATION = "CloudWatchLogs"
#: CloudWatch Logs: 10 account-level resource policies per Region, not adjustable.
POLICY_LIMIT = 10
_PUT_ACTIONS = {"logs:putlogevents", "logs:*", "*"}

_POLICY_ATTEMPTS = 3
_UPDATE_ATTEMPTS = 6
_UPDATE_RETRY_SECONDS = 5
#: How long is_complete accepts PENDING before failing. Set by the construct below
#: the Provider's total_timeout, so this message wins over the framework's
#: generic "Operation timed out".
_DEFAULT_ACTIVE_WAIT_SECONDS = 25 * 60


def _code(err: ClientError) -> str:
    return err.response.get("Error", {}).get("Code", "")


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _props(event: dict) -> dict:
    props = event.get("ResourceProperties", {}) or {}
    missing = [k for k in REQUIRED_PROPS if not props.get(k)]
    if missing:
        raise ValueError(f"Missing required properties: {', '.join(missing)}")
    return props


def _log_group_arn(props: dict, log_group: str) -> str:
    return (
        f"arn:{props['Partition']}:logs:{props['Region']}:{props['Account']}"
        f":log-group:{log_group}:*"
    )


def target_arns(props: dict) -> list[str]:
    """The two log-group ARNs X-Ray must be allowed to write to."""
    return [
        _log_group_arn(props, props["SpansLogGroup"]),
        _log_group_arn(props, props["ApplicationSignalsLogGroup"]),
    ]


def our_statement(props: dict) -> dict:
    """The documented Transaction Search statement."""
    p, r, a = props["Partition"], props["Region"], props["Account"]
    return {
        "Sid": "TransactionSearchXRayAccess",
        "Effect": "Allow",
        "Principal": {"Service": XRAY_PRINCIPAL},
        "Action": "logs:PutLogEvents",
        "Resource": target_arns(props),
        "Condition": {
            "ArnLike": {"aws:SourceArn": f"arn:{p}:xray:{r}:{a}:*"},
            "StringEquals": {"aws:SourceAccount": a},
        },
    }


def _statement_grants(statement: dict, arns: list[str]) -> bool:
    if statement.get("Effect") != "Allow":
        return False
    principal = statement.get("Principal") or {}
    services = _as_list(principal.get("Service")) if isinstance(principal, dict) else []
    if XRAY_PRINCIPAL not in services:
        return False
    actions = {str(a).lower() for a in _as_list(statement.get("Action"))}
    if not actions & _PUT_ACTIONS:
        return False
    patterns = [str(r) for r in _as_list(statement.get("Resource"))]
    return all(any(fnmatch.fnmatchcase(arn, pat) for pat in patterns) for arn in arns)


def policy_grants(document: str, arns: list[str]) -> bool:
    """True when any Allow statement lets X-Ray put log events to both ARNs."""
    try:
        parsed = json.loads(document or "{}")
    except json.JSONDecodeError:
        return False
    statements = _as_list(parsed.get("Statement")) if isinstance(parsed, dict) else []
    return any(isinstance(s, dict) and _statement_grants(s, arns) for s in statements)


def account_policies() -> list[dict]:
    """Every account-level CloudWatch Logs resource policy in this Region."""
    policies: list[dict] = []
    kwargs: dict = {"limit": 50}
    while True:
        page = logs.describe_resource_policies(**kwargs)
        for policy in page.get("resourcePolicies", []) or []:
            if policy.get("resourceArn"):
                continue
            if policy.get("policyScope") not in (None, "ACCOUNT"):
                continue
            policies.append(policy)
        token = page.get("nextToken")
        if not token:
            return policies
        kwargs["nextToken"] = token


def _limit_message(props: dict, policies: list[dict]) -> str:
    names = ", ".join(sorted(p.get("policyName", "?") for p in policies)) or "none"
    return (
        f"Cannot enable CloudWatch Transaction Search in {props['Region']}: the account "
        f"already has {len(policies)} CloudWatch Logs account-level resource policies and "
        f"the limit is {POLICY_LIMIT} per Region (not adjustable). Existing policies: "
        f"{names}. Add the TransactionSearchXRayAccess statement (xray.amazonaws.com "
        f"logs:PutLogEvents on {', '.join(target_arns(props))}) to an existing policy, "
        "free a slot, or set agents.runtime_tracing_enabled: false."
    )


def _decide_policy(props: dict) -> tuple[str, str, str | None]:
    """Return (outcome, policy name, document to put or None)."""
    arns = target_arns(props)
    name = props["PolicyName"]
    policies = account_policies()
    for policy in policies:
        if policy_grants(policy.get("policyDocument", ""), arns):
            return f"adopted:{policy.get('policyName')}", policy.get("policyName", ""), None
    ours = next((p for p in policies if p.get("policyName") == name), None)
    if ours is not None:
        try:
            doc = json.loads(ours.get("policyDocument") or "{}")
        except json.JSONDecodeError:
            doc = {}
        if not isinstance(doc, dict):
            doc = {}
        doc.setdefault("Version", "2012-10-17")
        doc["Statement"] = [*_as_list(doc.get("Statement")), our_statement(props)]
        return "merged", name, json.dumps(doc)
    if len(policies) >= POLICY_LIMIT:
        raise RuntimeError(_limit_message(props, policies))
    doc = {"Version": "2012-10-17", "Statement": [our_statement(props)]}
    return "created", name, json.dumps(doc)


def ensure_policy(props: dict) -> tuple[str, str]:
    """Adopt, merge or create the X-Ray write policy. Returns (outcome, policy name)."""
    for attempt in range(_POLICY_ATTEMPTS):
        outcome, name, document = _decide_policy(props)
        if document is None:
            return outcome, name
        try:
            logs.put_resource_policy(policyName=name, policyDocument=document)
            return outcome, name
        except ClientError as err:
            code = _code(err)
            if code == "LimitExceededException":
                return _adopt_after_limit(props)
            if code != "OperationAbortedException" or attempt == _POLICY_ATTEMPTS - 1:
                raise
            logger.info("Concurrent resource policy update; re-reading")
    raise RuntimeError("unreachable")  # pragma: no cover


def _adopt_after_limit(props: dict) -> tuple[str, str]:
    """Another writer took the last slot: adopt its grant, or fail with the limit message."""
    arns = target_arns(props)
    policies = account_policies()
    for policy in policies:
        if policy_grants(policy.get("policyDocument", ""), arns):
            return f"adopted:{policy.get('policyName')}", policy.get("policyName", "")
    raise RuntimeError(_limit_message(props, policies))


def ensure_destination() -> tuple[str, str]:
    """Adopt or switch the trace segment destination. Returns (outcome, status).

    Does not wait: ``is_complete`` waits for ``ACTIVE``.
    """
    current = xray.get_trace_segment_destination()
    if current.get("Destination") == DESTINATION:
        return "adopted", current.get("Status", "")
    return _switch_destination()


def _switch_destination() -> tuple[str, str]:
    for attempt in range(_UPDATE_ATTEMPTS):
        try:
            result = xray.update_trace_segment_destination(Destination=DESTINATION)
            return "enabled", result.get("Status", "")
        except ClientError as err:
            if _code(err) not in ("InvalidRequestException", "ThrottledException"):
                raise
            current = xray.get_trace_segment_destination()
            if current.get("Destination") == DESTINATION:
                return "adopted-after-race", current.get("Status", "")
            if attempt == _UPDATE_ATTEMPTS - 1:
                raise
            time.sleep(_UPDATE_RETRY_SECONDS)
    raise RuntimeError("unreachable")  # pragma: no cover


def _active_wait_seconds() -> int:
    return int(os.environ.get("ACTIVE_WAIT_SECONDS") or _DEFAULT_ACTIVE_WAIT_SECONDS)


def handler(event, context):  # noqa: ARG001
    """onEvent: write the policy and switch the destination; is_complete waits."""
    request_type = event.get("RequestType", "")
    props = _props(event)
    physical_id = f"transaction-search-{props['Account']}-{props['Region']}"

    if request_type == "Delete":
        logger.info("Delete: Transaction Search is account-wide and retained; no change")
        return {"PhysicalResourceId": physical_id}

    policy_outcome, policy_name = ensure_policy(props)
    destination_outcome, status = ensure_destination()
    logger.info(
        "Transaction Search: policy %s (%s), destination %s (%s)",
        policy_outcome,
        policy_name,
        destination_outcome,
        status,
    )
    return {
        "PhysicalResourceId": physical_id,
        "Data": {
            "PolicyOutcome": policy_outcome,
            "PolicyName": policy_name,
            "DestinationOutcome": destination_outcome,
            # The framework hands this Data to every is_complete poll.
            "WaitStartedAt": str(int(time.time())),
        },
    }


def is_complete(event, context):  # noqa: ARG001
    """isComplete: done once the destination is CloudWatchLogs and ACTIVE.

    PENDING returns ``IsComplete: False`` (the framework polls again) until
    ``ACTIVE_WAIT_SECONDS`` after onEvent, then raises so the resource FAILS with
    a message saying it is still PENDING. Anything other than PENDING or ACTIVE,
    or a destination no longer on CloudWatchLogs, raises at once.
    """
    if event.get("RequestType") == "Delete":
        return {"IsComplete": True}

    current = xray.get_trace_segment_destination()
    destination = current.get("Destination", "")
    status = current.get("Status", "")
    if destination != DESTINATION:
        raise RuntimeError(
            f"The X-Ray trace segment destination is {destination or 'unset'} ({status}), "
            f"not {DESTINATION}; something switched it back during the deploy. "
            "Re-run the deploy."
        )
    if status == "ACTIVE":
        return {"IsComplete": True, "Data": {"Status": status}}
    if status != "PENDING":
        raise RuntimeError(
            f"The X-Ray trace segment destination {DESTINATION} reports status {status!r}, "
            "expected ACTIVE or PENDING."
        )

    started = int((event.get("Data") or {}).get("WaitStartedAt") or time.time())
    waited = int(time.time()) - started
    limit = _active_wait_seconds()
    if waited >= limit:
        raise RuntimeError(
            f"CloudWatch Transaction Search is still PENDING after {waited // 60} minutes "
            f"(the X-Ray trace segment destination is {DESTINATION} but not yet ACTIVE), so "
            "the agent runtimes' trace deliveries would fail. Re-run the deploy once "
            "`aws xray get-trace-segment-destination` reports ACTIVE."
        )
    logger.info("Trace segment destination PENDING after %ds (limit %ds)", waited, limit)
    return {"IsComplete": False}
