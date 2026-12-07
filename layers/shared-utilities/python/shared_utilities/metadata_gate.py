"""Metadata write-mode gate — the ONE shared implementation.

Decides whether a metadata write advances the ``production`` alias or is held
as a ``candidate``. Both write paths call this module — the inline
``PATCH /metadata`` handlers (Asset / Entity / Collections) and, when the plan's
S3 lands, the pipeline node middleware. Never re-implement this rule per
service: drift here is exactly how a governed namespace gets silently
overwritten.

Gate logic:

- ``direct``  -> production
- ``gated``   -> production iff compliant (when required) AND confidence >= threshold
- ``review``  -> candidate until a human promotes
- unknown / ``None`` mode -> candidate (**fail-closed**)
- ``dry_run=True`` -> candidate ALWAYS (hard invariant: a dry-run/preview never
  writes production, regardless of mode)
- ``require_distinct_promoter=True`` -> candidate ALWAYS (hard invariant: a
  namespace that demands two pairs of eyes cannot have production reached by the
  write itself, only by a later promote performed by a different principal)

Pure Python — no AWS imports (usable from domain layers and node middleware
alike). Intentionally NOT exported from the package barrel; import the
submodule directly (same convention as ``permissions.py``)::

    from shared_utilities.metadata_gate import resolve_gate_outcome
"""

from __future__ import annotations

# Alias states a gate outcome can target.
OUTCOME_PRODUCTION = "production"
OUTCOME_CANDIDATE = "candidate"

# The write modes the gate understands. Anything else fails closed.
WRITE_MODES = ("direct", "gated", "review")

# Compliance statuses that count as "compliant" for the gated check.
# ``unvalidated`` is NOT compliant: a gated namespace demands positive proof.
_COMPLIANT_STATUSES = frozenset({"compliant"})


def resolve_gate_outcome(
    write_mode: str | None,
    *,
    compliance_status: str | None = None,
    confidence: float | None = None,
    confidence_threshold: float | None = None,
    require_compliant: bool = True,
    dry_run: bool = False,
    require_distinct_promoter: bool = False,
) -> str:
    """Resolve a metadata write's alias target: ``production`` or ``candidate``.

    Args:
        write_mode: Resolved namespace write mode (``direct``/``gated``/``review``).
            ``None`` or an unknown value fails closed to candidate.
        compliance_status: The write's validation outcome (``compliant`` /
            ``non_compliant`` / ``unvalidated``). Only consulted for ``gated``.
        confidence: Writer-reported confidence (pipeline nodes). ``None`` (e.g.
            human writes) never satisfies a threshold.
        confidence_threshold: Namespace-config threshold for ``gated``. ``None``
            means "no threshold configured" — confidence is not required.
        require_compliant: Namespace-config flag (default True): ``gated``
            requires a compliant write to advance.
        dry_run: Hard invariant — a dry-run/preview never writes production.
        require_distinct_promoter: Hard invariant — the namespace's four-eyes flag.
            When set, the WRITE may never advance production: doing
            so lets an author publish their own version in a single call and the
            second principal is never involved. Production is then reachable only
            through the promote path, which compares the promoting principal
            against the version's author. Checked BEFORE ``direct``, because
            ``direct`` would otherwise walk straight past it.

    Returns:
        ``"production"`` or ``"candidate"``.
    """
    if dry_run:
        return OUTCOME_CANDIDATE

    # Four-eyes outranks the write mode. A namespace can be `direct` (or a
    # `gated` one whose write is compliant and confident) and still require a
    # distinct promoter: those settings say "this write is trustworthy enough to
    # publish", while this one says "no author publishes their own work". The
    # stricter claim wins, otherwise the flag is enforced on promote and bypassed
    # by simply never promoting.
    if require_distinct_promoter:
        return OUTCOME_CANDIDATE

    if write_mode == "direct":
        return OUTCOME_PRODUCTION

    if write_mode == "gated":
        if require_compliant and (compliance_status not in _COMPLIANT_STATUSES):
            return OUTCOME_CANDIDATE
        if confidence_threshold is not None and (
            confidence is None or confidence < confidence_threshold
        ):
            return OUTCOME_CANDIDATE
        return OUTCOME_PRODUCTION

    # review, None, and anything unrecognized: fail closed.
    return OUTCOME_CANDIDATE
