"""Configurable authorization-decision severity policy.

The authorizer first tagged every decision with a *fixed* minimal severity (deny + sensitive
permit → warning; else info). This module makes severity **configurable** and adds
an **emission threshold** so operators can tune which decisions are retained /
surfaced without a code change.

Two config knobs, read from the environment (so the authorizer bundle needs no
layer import and the knob travels with the Lambda's env — flip it in infra/SSM
and it takes effect on the next warm/cold start):

* ``AUDIT_SEVERITY_OVERRIDES`` — optional JSON mapping of an action verb (the
  part after ``:``) to a severity level, letting an operator raise/lower a
  specific verb (e.g. ``{"read": "info", "export": "critical"}``). Applies to
  PERMITs; a DENY is always at least ``warning``.
* ``AUDIT_MIN_SEVERITY`` — the minimum level an event must meet to be EMITTED
  (default ``info`` = emit everything). Set to ``warning`` to drop routine
  read/list permits; ``critical`` to keep only the most sensitive. This is the
  "which decisions are retained/surfaced adjusts accordingly" knob (AC #2).

Severity ordering: ``info`` < ``warning`` < ``error`` < ``critical`` (the
platform's four activity levels — ``shared_utilities.activity.SEVERITIES``;
this bundle keeps its own copy for the same no-layer-import reason).

Self-contained (no layer / no domain imports) — same constraint as the other
authorizer bundle modules (``avp_client``, ``audit_emitter``, ``resource_attributes``).
"""

from __future__ import annotations

import json
import os

from aws_lambda_powertools import Logger

logger = Logger(child=True)

# --- severity ordering ------------------------------------------------------
SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"
SEVERITY_CRITICAL = "critical"

_SEVERITY_RANK = {
    SEVERITY_INFO: 10,
    SEVERITY_WARNING: 20,
    SEVERITY_ERROR: 30,
    SEVERITY_CRITICAL: 40,
}

# Default sensitive verbs whose PERMIT is warning-worthy (the original fixed set).
_SENSITIVE_VERBS = frozenset({"delete", "manage", "create", "update"})

_DEFAULT_MIN_SEVERITY = SEVERITY_INFO


def _verb(action: str) -> str:
    """The action verb (part after ``:``), lowercased — e.g. ``assets:delete`` → ``delete``."""
    return action.rsplit(":", 1)[-1].lower() if action else ""


def _load_overrides() -> dict[str, str]:
    """Parse ``AUDIT_SEVERITY_OVERRIDES`` (verb → severity). Malformed → ignored."""
    raw = os.environ.get("AUDIT_SEVERITY_OVERRIDES", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return {}
        # Keep only recognised severity values; lowercase verb keys.
        return {
            str(k).lower(): str(v).lower()
            for k, v in parsed.items()
            if str(v).lower() in _SEVERITY_RANK
        }
    except (ValueError, TypeError):
        logger.warning("Malformed AUDIT_SEVERITY_OVERRIDES — ignoring")
        return {}


def compute_severity(is_deny: bool, action: str) -> str:
    """Compute the configurable severity for a decision.

    Rules:
    * A DENY is always audit-relevant → at least ``warning`` (an override may
      raise it to ``critical`` but never lower a deny below warning).
    * A PERMIT uses the override for its verb if present, else ``warning`` for a
      sensitive verb (delete/manage/create/update), else ``info``.
    """
    overrides = _load_overrides()
    verb = _verb(action)

    if is_deny:
        base = SEVERITY_WARNING
        override = overrides.get(verb)
        # A deny may only be RAISED by an override, never lowered below warning.
        if override and _SEVERITY_RANK[override] > _SEVERITY_RANK[base]:
            return override
        return base

    if verb in overrides:
        return overrides[verb]
    return SEVERITY_WARNING if verb in _SENSITIVE_VERBS else SEVERITY_INFO


def min_severity() -> str:
    """The configured minimum severity for emission (default ``info``)."""
    configured = os.environ.get("AUDIT_MIN_SEVERITY", "").strip().lower()
    return configured if configured in _SEVERITY_RANK else _DEFAULT_MIN_SEVERITY


def should_emit(severity: str) -> bool:
    """Whether an event of ``severity`` meets the configured emission threshold.

    Changing ``AUDIT_MIN_SEVERITY`` adjusts which decisions are retained/surfaced
    — e.g. raising it to ``warning`` drops routine read permits.
    An unknown severity is treated as ``info`` (emit unless the floor excludes it).
    """
    rank = _SEVERITY_RANK.get(severity, _SEVERITY_RANK[SEVERITY_INFO])
    return rank >= _SEVERITY_RANK[min_severity()]
