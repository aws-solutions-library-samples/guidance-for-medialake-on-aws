"""AWS resource naming utilities for Media Lake.

Centralizes the logic for turning arbitrary identifiers (pipeline IDs, node
aliases, connector IDs, ...) into names that satisfy each AWS service's naming
constraints — both the *character set* a service accepts and its *maximum
length*. Every runtime provisioner that creates AWS resources should build its
names through the helpers here so the rules live in one place instead of being
re-derived (and occasionally gotten wrong) at each call site.

Why this matters: services such as EventBridge reject a ``PutTargets`` call when
a target ``Id`` exceeds 64 characters, and Lambda/IAM reject names over their
own limits. Deriving names by hand means any change to a resource prefix,
environment name, or embedded UUID can silently push a name over the limit and
fail deployment. Routing every name through :func:`sanitize_resource_name`
guarantees the result is always within spec before the provisioning call is
made.

Coverage today: Lambda functions, EventBridge rules and target IDs, SQS queues,
IAM roles, and Step Functions state machines, plus a generic
:func:`sanitize_resource_name` / :func:`build_resource_name` pair for any other
resource.

Usage:
    from shared_utilities.resource_naming import (
        build_lambda_function_name,
        build_eventbridge_rule_name,
        build_eventbridge_target_id,
    )

    fn = build_lambda_function_name(prefix, env, "pipe", pipeline_id[:8], alias)
    rule = build_eventbridge_rule_name(prefix, env, "pipe-rule", pipeline_id, idx)
    target_id = build_eventbridge_target_id(rule)
"""

import hashlib
import re
import unicodedata

# ---------------------------------------------------------------------------
# Per-service length limits (bare-name form, not ARNs)
# ---------------------------------------------------------------------------
# Lambda function names: ``[a-zA-Z0-9-_]+``, <= 64 chars (CreateFunction).
LAMBDA_FUNCTION_NAME_MAX_LENGTH = 64
# EventBridge rule names: ``[\.\-_A-Za-z0-9]+``, <= 64 chars (PutRule).
EVENTBRIDGE_RULE_NAME_MAX_LENGTH = 64
# EventBridge target IDs: ``[\.\-_A-Za-z0-9]+``, <= 64 chars (PutTargets).
EVENTBRIDGE_TARGET_ID_MAX_LENGTH = 64
# SQS (standard) queue names: ``[a-zA-Z0-9_-]+``, <= 80 chars. FIFO queues must
# additionally end in ``.fifo`` (which counts toward the 80) — callers that
# need FIFO should append the suffix themselves after building the base name.
SQS_QUEUE_NAME_MAX_LENGTH = 80
# IAM role names: ``[\w+=,.@-]+``, <= 64 chars (CreateRole RoleName).
IAM_ROLE_NAME_MAX_LENGTH = 64
# ECS task-definition families: ``[a-zA-Z0-9_-]+``, <= 255 chars
# (RegisterTaskDefinition family).
ECS_TASK_FAMILY_MAX_LENGTH = 255
# Step Functions state machine names: <= 80 chars. The service also forbids a
# set of special/whitespace characters; restricting to ``[A-Za-z0-9_-]`` is a
# safe subset.
STEP_FUNCTIONS_NAME_MAX_LENGTH = 80

# Length of the deterministic hash appended when a name must be truncated.
_HASH_SUFFIX_LENGTH = 8

# ---------------------------------------------------------------------------
# Character-set profiles
# ---------------------------------------------------------------------------
# Each pattern matches runs of *illegal* characters, which are collapsed to a
# single separator. Underscores are legal and meaningful in most identifiers
# (e.g. ``source_media_info``) so they are preserved wherever the service
# allows them; only runs of the hyphen separator are collapsed afterwards.
#
# Lambda / SQS / Step Functions share the conservative alphanumeric set.
_CHARSET_ALNUM_US_HYPHEN = re.compile(r"[^A-Za-z0-9_-]+")
# EventBridge additionally permits the dot.
_CHARSET_EVENTBRIDGE = re.compile(r"[^A-Za-z0-9_.\-]+")
# IAM role names permit ``+ = , . @`` in addition to the alphanumeric set.
_CHARSET_IAM = re.compile(r"[^A-Za-z0-9_+=,.@\-]+")

_HYPHEN_RUN = re.compile(r"-{2,}")


# ---------------------------------------------------------------------------
# Generic core
# ---------------------------------------------------------------------------
def sanitize_resource_name(
    name: str,
    *,
    max_length: int,
    invalid_chars: re.Pattern[str] = _CHARSET_ALNUM_US_HYPHEN,
    fallback: str = "res",
) -> str:
    """Coerce an arbitrary string into a valid, length-bounded resource name.

    The result is guaranteed to:

    * contain only characters permitted by ``invalid_chars`` (illegal runs are
      replaced with a single hyphen),
    * have no leading/trailing separators and no repeated hyphens,
    * be non-empty (falling back to ``fallback`` when the input sanitizes away),
      and
    * be at most ``max_length`` characters.

    When the sanitized name exceeds ``max_length`` it is truncated and a short
    deterministic hash of the full sanitized name is appended, so two distinct
    inputs sharing a long common prefix do not collide. Because the hash is
    derived purely from the input, the same input always yields the same name —
    which is required for create / update / delete to address the same resource.

    Args:
        name: Candidate name (may contain illegal characters or be too long).
        max_length: Maximum allowed length for the target resource.
        invalid_chars: Compiled regex matching runs of characters to strip.
        fallback: Placeholder used when the sanitized name is empty.

    Returns:
        A sanitized, length-bounded resource name.

    Raises:
        ValueError: If ``max_length`` is too small to hold a hashed suffix.
    """
    if max_length < _HASH_SUFFIX_LENGTH + 2:
        raise ValueError(
            f"max_length must be at least {_HASH_SUFFIX_LENGTH + 2} to allow a hashed suffix"
        )

    cleaned = invalid_chars.sub("-", name)
    cleaned = _HYPHEN_RUN.sub("-", cleaned).strip("-_")
    if not cleaned:
        cleaned = fallback

    if len(cleaned) <= max_length:
        return cleaned

    # usedforsecurity is irrelevant here: this is a collision-avoidance tag,
    # not a security primitive. sha256 keeps static analysis (Bandit) happy.
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:_HASH_SUFFIX_LENGTH]
    keep = max_length - _HASH_SUFFIX_LENGTH - 1  # 1 char for the joining hyphen
    return f"{cleaned[:keep].rstrip('-_')}-{digest}"


def build_resource_name(
    *parts: str,
    max_length: int,
    invalid_chars: re.Pattern[str] = _CHARSET_ALNUM_US_HYPHEN,
    separator: str = "-",
    fallback: str = "res",
) -> str:
    """Build a sanitized resource name from ordered parts.

    Empty / ``None`` parts are dropped, the remainder are joined with
    ``separator`` and passed through :func:`sanitize_resource_name`.

    Args:
        *parts: Ordered name segments (prefix, environment, role, id, ...).
        max_length: Maximum allowed length for the target resource.
        invalid_chars: Compiled regex matching runs of characters to strip.
        separator: Separator placed between parts before sanitization.
        fallback: Placeholder used when the sanitized name is empty.

    Returns:
        A sanitized, length-bounded resource name.
    """
    raw = separator.join(str(part) for part in parts if part is not None and str(part) != "")
    return sanitize_resource_name(
        raw, max_length=max_length, invalid_chars=invalid_chars, fallback=fallback
    )


# ---------------------------------------------------------------------------
# Lambda function names
# ---------------------------------------------------------------------------
def sanitize_lambda_function_name(
    name: str,
    *,
    max_length: int = LAMBDA_FUNCTION_NAME_MAX_LENGTH,
) -> str:
    """Coerce an arbitrary string into a valid Lambda function name.

    Thin wrapper over :func:`sanitize_resource_name` using the Lambda character
    set (``[A-Za-z0-9_-]``) and 64-character limit.
    """
    return sanitize_resource_name(
        name,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        fallback="fn",
    )


def build_lambda_function_name(
    *parts: str,
    max_length: int = LAMBDA_FUNCTION_NAME_MAX_LENGTH,
    separator: str = "-",
) -> str:
    """Build a sanitized Lambda function name from ordered parts.

    Example:
        >>> build_lambda_function_name("ml2", "dev", "pipe", "dc3840c9", "source_media_info")
        '<prefix>-dev-pipe-dc3840c9-source_media_info'
    """
    return build_resource_name(
        *parts,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        separator=separator,
        fallback="fn",
    )


# ---------------------------------------------------------------------------
# ECS task-definition families
# ---------------------------------------------------------------------------
def build_ecs_task_family_name(
    *parts: str,
    max_length: int = ECS_TASK_FAMILY_MAX_LENGTH,
    separator: str = "-",
) -> str:
    """Build a sanitized ECS task-definition family name from ordered parts.

    The family is the addressable identity of a task definition: ``RunTask``
    with a bare family resolves the latest ACTIVE revision, which is how the
    ecs-dispatcher worker finds the definition the deploy worker registered
    without any extra channel between them — **both sides must build the name
    through this function**.

    Example:
        >>> build_ecs_task_family_name("ml2", "dev", "pipe", "dc3840c9", "stem_proxy")
        '<prefix>-dev-pipe-dc3840c9-stem_proxy'
    """
    return build_resource_name(
        *parts,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        separator=separator,
        fallback="task",
    )


# ---------------------------------------------------------------------------
# EventBridge rule names
# ---------------------------------------------------------------------------
def sanitize_eventbridge_rule_name(
    name: str,
    *,
    max_length: int = EVENTBRIDGE_RULE_NAME_MAX_LENGTH,
) -> str:
    """Coerce an arbitrary string into a valid EventBridge rule name (<= 64)."""
    return sanitize_resource_name(
        name,
        max_length=max_length,
        invalid_chars=_CHARSET_EVENTBRIDGE,
        fallback="rule",
    )


def build_eventbridge_rule_name(
    *parts: str,
    max_length: int = EVENTBRIDGE_RULE_NAME_MAX_LENGTH,
    separator: str = "-",
) -> str:
    """Build a sanitized EventBridge rule name from ordered parts (<= 64)."""
    return build_resource_name(
        *parts,
        max_length=max_length,
        invalid_chars=_CHARSET_EVENTBRIDGE,
        separator=separator,
        fallback="rule",
    )


# ---------------------------------------------------------------------------
# EventBridge target IDs
# ---------------------------------------------------------------------------
def build_eventbridge_target_id(
    rule_name: str,
    suffix: str = "target",
    *,
    max_length: int = EVENTBRIDGE_TARGET_ID_MAX_LENGTH,
) -> str:
    """Build a sanitized EventBridge target ID for a rule (<= 64 chars).

    Target IDs default to ``{rule_name}-{suffix}``. When the rule name is long
    enough that appending the suffix would exceed the 64-character
    ``PutTargets`` limit, the combined value is deterministically truncated and
    hashed. A target ID that already fits is returned verbatim, so IDs for
    existing (successfully deployed) rules are unchanged and ``PutTargets``
    remains idempotent.

    Args:
        rule_name: The rule the target belongs to.
        suffix: Discriminator appended to the rule name (default ``"target"``).
        max_length: Maximum allowed length (defaults to the 64-char limit).

    Returns:
        A sanitized, length-bounded EventBridge target ID.
    """
    return build_resource_name(
        rule_name,
        suffix,
        max_length=max_length,
        invalid_chars=_CHARSET_EVENTBRIDGE,
        fallback="target",
    )


# ---------------------------------------------------------------------------
# SQS queue names
# ---------------------------------------------------------------------------
def sanitize_sqs_queue_name(
    name: str,
    *,
    max_length: int = SQS_QUEUE_NAME_MAX_LENGTH,
) -> str:
    """Coerce an arbitrary string into a valid (standard) SQS queue name (<= 80).

    FIFO queues must end in ``.fifo``; build the base name here and append the
    suffix afterwards (the suffix counts toward the 80-character limit).
    """
    return sanitize_resource_name(
        name,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        fallback="queue",
    )


def build_sqs_queue_name(
    *parts: str,
    max_length: int = SQS_QUEUE_NAME_MAX_LENGTH,
    separator: str = "-",
) -> str:
    """Build a sanitized (standard) SQS queue name from ordered parts (<= 80)."""
    return build_resource_name(
        *parts,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        separator=separator,
        fallback="queue",
    )


# ---------------------------------------------------------------------------
# IAM role names
# ---------------------------------------------------------------------------
def sanitize_iam_role_name(
    name: str,
    *,
    max_length: int = IAM_ROLE_NAME_MAX_LENGTH,
) -> str:
    """Coerce an arbitrary string into a valid IAM role name (<= 64)."""
    return sanitize_resource_name(
        name,
        max_length=max_length,
        invalid_chars=_CHARSET_IAM,
        fallback="role",
    )


def build_iam_role_name(
    *parts: str,
    max_length: int = IAM_ROLE_NAME_MAX_LENGTH,
    separator: str = "-",
) -> str:
    """Build a sanitized IAM role name from ordered parts (<= 64)."""
    return build_resource_name(
        *parts,
        max_length=max_length,
        invalid_chars=_CHARSET_IAM,
        separator=separator,
        fallback="role",
    )


# ---------------------------------------------------------------------------
# Step Functions state machine names
# ---------------------------------------------------------------------------
def sanitize_step_functions_name(
    name: str,
    *,
    max_length: int = STEP_FUNCTIONS_NAME_MAX_LENGTH,
) -> str:
    """Coerce an arbitrary string into a valid Step Functions name (<= 80)."""
    return sanitize_resource_name(
        name,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        fallback="sfn",
    )


def build_step_functions_name(
    *parts: str,
    max_length: int = STEP_FUNCTIONS_NAME_MAX_LENGTH,
    separator: str = "-",
) -> str:
    """Build a sanitized Step Functions state machine name from parts (<= 80)."""
    return build_resource_name(
        *parts,
        max_length=max_length,
        invalid_chars=_CHARSET_ALNUM_US_HYPHEN,
        separator=separator,
        fallback="sfn",
    )


# ---------------------------------------------------------------------------
# Friendly, console-identifiable per-pipeline resource names
# ---------------------------------------------------------------------------
#: Number of hex characters of the pipeline id kept as the trailing unique
#: discriminator. Twelve hex digits give ~2.8e14 buckets — collisions are
#: astronomically unlikely at any realistic pipeline count — while leaving the
#: bulk of each resource's length budget for the human-readable friendly slug.
PIPELINE_UID_LENGTH = 12


def _pipeline_uid(pipeline_id: str, length: int = PIPELINE_UID_LENGTH) -> str:
    """Return a stable, charset-safe unique discriminator for a pipeline.

    The tail of a UUID-shaped id carries the most entropy, so the trailing
    ``length`` hex characters are preferred. When the id is not a clean hex/UUID
    value (custom ids, non-hex characters), a deterministic SHA-256 prefix of
    the id is used instead, guaranteeing the discriminator is always
    ``[a-f0-9]{length}`` and always the same for the same input.
    """
    hex_only = re.sub(r"[^a-fA-F0-9]", "", pipeline_id).lower()
    if len(hex_only) >= length:
        # Prefer the tail (matches how a UUID's random bits are distributed and
        # the ``a6e4-9ddd2886f425`` shape the product owner referenced).
        return hex_only[-length:]
    return hashlib.sha256(pipeline_id.encode("utf-8")).hexdigest()[:length]


def _separator_join(parts: list[str], separator: str = "-") -> str:
    """Join non-empty parts with ``separator`` (helper for length math)."""
    return separator.join(p for p in parts if p is not None and str(p) != "")


def _friendly_slug(name: str, invalid_chars: re.Pattern[str]) -> str:
    """Sanitize a human-readable name into a resource-name-safe slug.

    Illegal runs collapse to a single hyphen, repeated hyphens collapse, and
    leading/trailing separators are stripped. Returns ``""`` when the name is
    empty or sanitizes away entirely (so the caller omits the segment).
    """
    if not name:
        return ""
    # Fold accented letters to their ASCII base ("Café" -> "Cafe") before the
    # charset strip, so a non-ASCII name keeps its letters instead of being
    # shredded into hyphens. Characters with no ASCII decomposition (CJK, emoji)
    # are still removed by the charset pass below.
    folded = unicodedata.normalize("NFKD", name)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    cleaned = invalid_chars.sub("-", folded)
    cleaned = _HYPHEN_RUN.sub("-", cleaned).strip("-_")
    return cleaned


#: Upper bound on a stored pipeline resource slug. Larger than any per-resource
#: slug budget (the state machine's is the widest, ~57 chars minus the prefix
#: and environment), so capping here never changes a generated name — it only
#: keeps the persisted value bounded.
PIPELINE_RESOURCE_SLUG_MAX_LENGTH = 64


def pipeline_resource_slug(pipeline_name: str) -> str:
    """Derive the console-friendly slug embedded in a pipeline's resource names.

    The display name may contain spaces, punctuation, accents, or emoji; the
    slug is its resource-name-safe form (``[A-Za-z0-9_-]``). Callers compute it
    ONCE — at a pipeline's first deploy — and persist it, because resource
    names are addressed by recomputation: deriving the slug from the live name
    on every deploy would point a renamed pipeline at resources that do not
    exist. Returns ``""`` when nothing survives sanitization, in which case
    resource names use the id-only form.
    """
    slug = _friendly_slug(pipeline_name or "", _CHARSET_ALNUM_US_HYPHEN)
    return slug[:PIPELINE_RESOURCE_SLUG_MAX_LENGTH].strip("-_")


def infer_pipeline_resource_slug(
    resource_name: str,
    resource_prefix: str,
    environment: str,
    infix: str,
    pipeline_id: str,
    uid_length: int = PIPELINE_UID_LENGTH,
) -> str | None:
    """Recover the slug an already-deployed resource name was built with.

    Inverse of :func:`build_pipeline_resource_name` for a name with no extra
    suffix (e.g. the state machine). Used to pin the slug of pipelines deployed
    before the slug was persisted, so their next deploy keeps addressing the
    same resources even if the pipeline was renamed in the meantime.

    Returns the slug (``""`` for an id-only name), or ``None`` when the name
    was not produced by this scheme for this pipeline.
    """
    head = _separator_join([str(resource_prefix), str(environment), str(infix)])
    uid = _pipeline_uid(str(pipeline_id), uid_length)
    if resource_name == f"{head}-{uid}":
        return ""
    start, end = f"{head}-", f"-{uid}"
    if resource_name.startswith(start) and resource_name.endswith(end):
        slug = resource_name[len(start) : len(resource_name) - len(end)]
        if slug and not _CHARSET_ALNUM_US_HYPHEN.search(slug):
            return slug
    return None


def build_pipeline_resource_name(
    resource_prefix: str,
    environment: str,
    infix: str,
    pipeline_id: str,
    pipeline_name: str = "",
    *extra_suffix: str,
    max_length: int,
    uid_length: int = PIPELINE_UID_LENGTH,
    invalid_chars: re.Pattern[str] = _CHARSET_ALNUM_US_HYPHEN,
) -> str:
    """Build a console-identifiable per-pipeline resource name.

    Produces names of the shape::

        {resource_prefix}-{environment}-{infix}-{friendly-slug}-{uid}

    with any ``extra_suffix`` segments placed after the uid, e.g. a trigger
    queue's ``trigger``/``trigger-dlq`` discriminator::

        {resource_prefix}-{environment}-{infix}-{friendly-slug}-{uid}-{suffix}

    The ``{resource_prefix}-{environment}-{infix}`` head and the trailing
    ``{uid}`` are ALWAYS preserved intact; only the friendly slug is truncated
    when the total would exceed ``max_length``. This is deliberate:

    * The head is load-bearing — IAM policies scope per-pipeline access by the
      ``{prefix}-{env}-pipeline-*`` / ``{prefix}-{env}-pipe-*`` globs, and the
      cleanup tooling matches on the same prefixes. Changing it silently breaks
      authorization and teardown.
    * The uid guarantees uniqueness (two pipelines may share a friendly name)
      and must survive so create/update/delete address the same resource.

    When ``pipeline_name`` is empty (or sanitizes away entirely) the friendly
    segment is omitted and the name degrades to
    ``{prefix}-{env}-{infix}-{uid}[-{suffix}]`` — backward compatible with the
    id-only scheme.

    The result is deterministic and always within ``max_length`` and the target
    service's character set.

    Args:
        resource_prefix: Platform resource prefix (e.g. ``"ml2b"``).
        environment: Deployment environment (e.g. ``"dev"``).
        infix: Resource-family infix (``"pipeline"`` for the state machine,
            ``"pipe"`` for Lambdas/queues/rules) — this is what the IAM globs
            match, so callers MUST pass the same value the policies expect.
        pipeline_id: The pipeline identifier (drives the uid).
        pipeline_name: Human-readable pipeline name; slugified into the middle
            of the name for console identification. Optional.
        *extra_suffix: Additional trailing segments placed AFTER the uid
            (e.g. ``"trigger"``, ``"trigger-dlq"``, a trigger index).
        max_length: Maximum length accepted by the target AWS service.
        uid_length: Number of hex chars in the trailing uid.
        invalid_chars: Compiled regex matching runs of characters to strip
            (defaults to the conservative ``[A-Za-z0-9_-]`` set shared by
            Lambda/SQS/Step Functions).

    Returns:
        A sanitized, length-bounded, deterministic resource name.
    """
    prefix_part = str(resource_prefix)
    env_part = str(environment)
    infix_part = str(infix)
    uid = _pipeline_uid(str(pipeline_id), uid_length)

    # Head and tail are load-bearing and must survive intact (see docstring).
    head_parts = [prefix_part, env_part, infix_part]
    suffix_parts = [str(s) for s in extra_suffix if s is not None and str(s) != ""]
    tail_parts = [uid, *suffix_parts]
    head = _separator_join(head_parts)
    tail = _separator_join(tail_parts)

    # Budget for the friendly slug is whatever remains after the head, the tail,
    # and BOTH joining hyphens (head-slug and slug-tail). If the slug is dropped
    # only one hyphen (head-tail) is emitted, so the id-only name is strictly
    # shorter and always fits.
    slug_budget = max_length - len(head) - len(tail) - 2

    friendly = _friendly_slug(pipeline_name, invalid_chars)
    friendly = friendly[:slug_budget].strip("-_") if friendly and slug_budget >= 1 else ""

    name = f"{head}-{friendly}-{tail}" if friendly else f"{head}-{tail}"

    # By construction the name fits; assert to guard against future edits and to
    # document the invariant. The head/tail themselves are already charset-safe
    # (prefix/env/infix are controlled inputs and the uid is hex).
    assert len(name) <= max_length, (
        f"Generated pipeline resource name {name!r} of length {len(name)} "
        f"exceeds limit {max_length}"
    )
    return name


# ---------------------------------------------------------------------------
# Step Functions vended log groups (per-pipeline, tenant-addressable)
# ---------------------------------------------------------------------------
# CloudWatch Logs log-group names allow ``[A-Za-z0-9_./#-]`` and are capped at
# 512 characters. Step Functions writes execution history to a log group under
# the ``/aws/vendedlogs/states/`` root.
LOG_GROUP_NAME_MAX_LENGTH = 512

#: Root path Step Functions requires (well, strongly prefers) for vended logs.
#: Also matched by the pre-deployment cleanup's ``LOG_GROUP_PREFIXES``, so a
#: group built here is swept by the same tooling as any other vended log group.
SFN_VENDED_LOG_ROOT = "/aws/vendedlogs/states"

#: Literal path markers. The reader locates the tenant by finding the marker,
#: NOT by positional index — so changing the resource prefix or environment
#: name can never silently shift which segment is read as the tenant.
_TENANT_MARKER = "tenant"
_PIPELINE_MARKER = "pipeline"

# Illegal characters for a single log-group path SEGMENT. ``/`` is excluded on
# purpose: a slash inside a segment would forge an extra path level and break
# the marker-based parse.
_CHARSET_LOG_GROUP_SEGMENT = re.compile(r"[^A-Za-z0-9_.#-]+")


def sanitize_log_group_segment(value: str) -> str:
    """Sanitize one path segment of a CloudWatch log-group name.

    Collapses any run of characters CloudWatch Logs rejects — and any ``/``,
    which would forge a path level — into a single underscore.

    Args:
        value: Raw segment (a tenant id, pipeline id, ...).

    Returns:
        A segment safe to embed between ``/`` separators. Empty input returns
        ``"unknown"`` so a name is never built with an empty path level (which
        CloudWatch rejects and which would make the parse ambiguous).
    """
    cleaned = _CHARSET_LOG_GROUP_SEGMENT.sub("_", value or "").strip("_")
    return cleaned or "unknown"


def build_sfn_log_group_name(
    resource_prefix: str,
    environment: str,
    tenant_id: str,
    pipeline_id: str,
) -> str:
    """Build the vended log-group name for one pipeline's state machine.

    The name is SELF-DESCRIBING: it carries the owning tenant and pipeline as
    marker-delimited path segments::

        /aws/vendedlogs/states/{prefix}-{env}-pipe/tenant/{tenant}/pipeline/{pid}

    That is the whole point of the shape. A CloudWatch Logs subscription
    payload identifies its source only by ``logGroup`` — individual log events
    carry no tenant — and every execution-row read is tenant-partitioned. With
    the tenant in the group name the ingest consumer resolves the partition
    from the delivery envelope itself, with no per-event DynamoDB lookup on the
    hot path and no tenant-free index to maintain.

    One group per pipeline (not per tenant, not one global group) so retention,
    subscription, and teardown are all per-pipeline decisions, and so a
    pipeline's deletion removes exactly its own logs. Step Functions supports a
    single logging destination per state machine, so per-*step* separation is
    not expressible here — step attribution comes from the ``name`` field
    inside each history event, and per-step log *streams* are what the
    execution's own log stream naming provides.

    Args:
        resource_prefix: Platform resource prefix (e.g. ``"ml2"``).
        environment: Deployment environment (e.g. ``"dev"``).
        tenant_id: Owning tenant id.
        pipeline_id: Owning pipeline id.

    Returns:
        A log-group name within CloudWatch's 512-character limit. If the full
        name would overflow, the PIPELINE segment is truncated with a
        deterministic hash suffix — never the tenant segment, which must
        survive intact for the parse to resolve a partition.
    """
    family = (
        f"{sanitize_log_group_segment(resource_prefix)}-"
        f"{sanitize_log_group_segment(environment)}-pipe"
    )
    tenant = sanitize_log_group_segment(tenant_id)
    pipeline = sanitize_log_group_segment(pipeline_id)

    head = f"{SFN_VENDED_LOG_ROOT}/{family}/{_TENANT_MARKER}/{tenant}/{_PIPELINE_MARKER}/"
    budget = LOG_GROUP_NAME_MAX_LENGTH - len(head)
    if budget < len(pipeline):
        digest = hashlib.sha256(pipeline.encode("utf-8")).hexdigest()[:_HASH_SUFFIX_LENGTH]
        keep = max(0, budget - (_HASH_SUFFIX_LENGTH + 1))
        pipeline = f"{pipeline[:keep]}-{digest}" if keep else digest
    return f"{head}{pipeline}"


def parse_sfn_log_group_name(log_group_name: str) -> tuple[str, str]:
    """Resolve ``(tenant_id, pipeline_id)`` from a vended log-group name.

    The inverse of :func:`build_sfn_log_group_name`. Segments are located by
    their literal markers rather than by position, so the parse is unaffected
    by the length or content of the ``{prefix}-{env}-pipe`` family segment.

    Args:
        log_group_name: A CloudWatch log-group name, from the ``logGroup``
            field of a Logs subscription payload.

    Returns:
        ``(tenant_id, pipeline_id)``, or ``("", "")`` when the name was not
        produced by :func:`build_sfn_log_group_name`. Returning empties rather
        than raising is deliberate: an unrecognised group means "not ours", and
        the caller must skip it rather than guess a tenant.
    """
    if not log_group_name or not log_group_name.startswith(f"{SFN_VENDED_LOG_ROOT}/"):
        return "", ""
    parts = log_group_name.split("/")
    found: dict[str, str] = {}
    for marker in (_TENANT_MARKER, _PIPELINE_MARKER):
        try:
            index = parts.index(marker)
        except ValueError:
            return "", ""
        if index + 1 >= len(parts) or not parts[index + 1]:
            return "", ""
        found[marker] = parts[index + 1]
    return found[_TENANT_MARKER], found[_PIPELINE_MARKER]
