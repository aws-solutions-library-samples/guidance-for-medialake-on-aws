"""Identity deploy-time gates — pure domain logic, no AWS imports.

The identity design makes review a **per-pipeline policy** (``review_mode``:
``required`` / ``confidence`` / ``off``), and unattended naming a
**deployment** decision (``faces.unattended_identities``). This module is where the
two meet: a pipeline may only select a review mode the deployment permits.

**Why deploy time and not execution time.** A pipeline that names people without a
review in a deployment that forbids it must not be deployable, because the failure
at execution time is not a failure — it is a person named with nobody asked, and
by the time anyone notices the row exists. Failing the deploy is the only point
where the answer is still cheap. The deployment rule says exactly this: "``review_mode``
values other than ``required`` are rejected at pipeline deploy".

**Why the auto-accept floor is here too.** ``IDENTITY_AUTO_ACCEPT`` is a template
variable so an importer can raise it, and a floor of 95.0 is enforced at deploy
for the same reason: lowering the accept band is the one knob that converts
"a reviewer looks at it" into "the machine decided", silently, per match.
``IDENTITY_REVIEW_FLOOR`` is deliberately NOT adjustable — lowering it does not
create risk, it creates review volume, and an importer who wants less of that
raises the accept band instead.

"""

from __future__ import annotations

__all__ = [
    "REVIEW_MODE_REQUIRED",
    "REVIEW_MODE_CONFIDENCE",
    "REVIEW_MODE_OFF",
    "REVIEW_MODES",
    "UNATTENDED_REVIEW_MODES",
    "IDENTITY_AUTO_ACCEPT_FLOOR",
    "IDENTITY_AUTO_ACCEPT_CEILING",
    "IdentityGateViolation",
    "review_mode_requires_unattended",
    "validate_identity_gates",
]

#: Every candidate resolution becomes a review. The default, and the only mode a
#: review-gated deployment permits.
REVIEW_MODE_REQUIRED = "required"

#: Candidates are routed by confidence band: at/above the accept band they resolve
#: unattended, inside the review band they become reviews, below it they stay
#: evidence only.
REVIEW_MODE_CONFIDENCE = "confidence"

#: No reviews are created; the review band folds into the evidence-only band.
REVIEW_MODE_OFF = "off"

#: The closed set. An unrecognized value is rejected rather than defaulted,
#: because the plausible default is the permissive one and a typo would silently
#: select it.
REVIEW_MODES: frozenset[str] = frozenset(
    {REVIEW_MODE_REQUIRED, REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF}
)

#: The modes that let a machine resolve an identity with no human in the loop.
UNATTENDED_REVIEW_MODES: frozenset[str] = frozenset({REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF})

#: Floor for the ``IDENTITY_AUTO_ACCEPT`` template variable. Rekognition
#: similarity is 0-100, so this is a percentage, not a 0..1 confidence.
IDENTITY_AUTO_ACCEPT_FLOOR = 95.0

#: 100.0 is a legal value — it means "only an exact match auto-accepts", which is
#: the most conservative setting, not an invalid one. Above 100 is not a stricter
#: policy, it is a value no match can reach, which would silently disable
#: auto-acceptance while reading as though it were configured.
IDENTITY_AUTO_ACCEPT_CEILING = 100.0


class IdentityGateViolation(Exception):
    """A pipeline's identity settings are not permitted by this deployment.

    Carries ``code`` so the deploy worker can surface the platform wire code
    without re-deriving it, and ``setting`` so an operator is told which knob to
    change rather than only that something is wrong.
    """

    def __init__(self, code: str, setting: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.setting = setting
        self.message = message


def review_mode_requires_unattended(review_mode: str) -> bool:
    """Whether a review mode needs ``faces.unattended_identities``."""
    return review_mode in UNATTENDED_REVIEW_MODES


def validate_identity_gates(
    settings: dict[str, object] | None,
    *,
    unattended_identities_permitted: bool,
) -> None:
    """Validate a pipeline's identity settings against the deployment gates.

    ``settings`` is the pipeline's resolved identity settings block — the template
    variables an importer filled in. ``None`` or an empty mapping means the
    pipeline declares no identity settings at all, which is every pipeline that
    does not do identity work, so it passes untouched: this is not a check every
    pipeline has to satisfy, it is a check on pipelines that claim to name people.

    Args:
        settings: Mapping that may carry ``review_mode`` and
            ``identity_auto_accept``. Keys are accepted in snake_case and
            camelCase, because the block arrives from a template variable set that
            is authored in either.
        unattended_identities_permitted: The deployment's
            ``faces.unattended_identities``.

    Raises:
        IdentityGateViolation: On an unknown ``review_mode``, on a mode the
            deployment forbids, or on an auto-accept threshold outside
            ``[95.0, 100.0]``.
    """
    if not settings:
        return

    review_mode = _read(settings, "review_mode", "reviewMode")
    if review_mode is not None:
        mode = str(review_mode).strip()
        if mode not in REVIEW_MODES:
            raise IdentityGateViolation(
                "PIPE_IDENTITY_REVIEW_MODE_INVALID",
                "review_mode",
                f"review_mode {mode!r} is not one of {sorted(REVIEW_MODES)}",
            )
        if review_mode_requires_unattended(mode) and not unattended_identities_permitted:
            raise IdentityGateViolation(
                "PIPE_IDENTITY_UNATTENDED_FORBIDDEN",
                "review_mode",
                f"review_mode {mode!r} resolves identities without a human review, but this "
                "deployment sets faces.unattended_identities=false. Deploy with "
                f"review_mode={REVIEW_MODE_REQUIRED!r}, or enable the deployment flag — "
                "which also requires faces.suggestion_enabled and faces.enrollment_enabled, "
                "since unattended naming with no collection to match against mints a fresh "
                "identity per asset.",
            )

    auto_accept = _read(settings, "identity_auto_accept", "identityAutoAccept")
    if auto_accept is not None:
        try:
            threshold = float(auto_accept)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise IdentityGateViolation(
                "PIPE_IDENTITY_AUTO_ACCEPT_INVALID",
                "identity_auto_accept",
                f"identity_auto_accept must be a number, got {auto_accept!r}",
            ) from exc
        if not IDENTITY_AUTO_ACCEPT_FLOOR <= threshold <= IDENTITY_AUTO_ACCEPT_CEILING:
            raise IdentityGateViolation(
                "PIPE_IDENTITY_AUTO_ACCEPT_INVALID",
                "identity_auto_accept",
                f"identity_auto_accept={threshold} is outside the permitted range "
                f"[{IDENTITY_AUTO_ACCEPT_FLOOR}, {IDENTITY_AUTO_ACCEPT_CEILING}]. Lowering the "
                "accept band converts 'a reviewer looks at it' into 'the machine decided', "
                "per match and silently, which is why the floor is not adjustable downward.",
            )


def _read(settings: dict[str, object], snake: str, camel: str) -> object | None:
    """Read a setting under either naming convention (snake wins)."""
    if snake in settings:
        return settings[snake]
    return settings.get(camel)
