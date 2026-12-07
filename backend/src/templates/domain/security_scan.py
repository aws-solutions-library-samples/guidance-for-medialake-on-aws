"""Publish-time secret/credential scanning — pure Python, no AWS imports.

A lightweight, high-precision gitleaks-style scan of resource bodies and
manifests. Critical findings block publish; a finding may be suppressed
only by a :class:`~domain.manifests.SecuritySuppression` carrying a recorded
justification, and the applied suppressions travel onto the published release
record so the decision is as durable as the content it covers.

This is a fast first line of defence over the common high-signal credential
patterns — not a replacement for full SAST/secret scanning (deeper scanning is a
follow-on).

"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

__all__ = [
    "SEVERITY_CRITICAL",
    "Finding",
    "SuppressionError",
    "apply_suppressions",
    "scan_findings",
    "scan_for_secrets",
]

#: Every pattern in this scanner is a credential match, and a matched credential is
#: critical by definition — there is no "medium" leaked key. The severity field
#: exists so a future lower-signal pattern class (entropy heuristics, say) can be
#: added without the blocking rule silently widening to cover it.
SEVERITY_CRITICAL = "critical"

# High-precision patterns only — chosen to avoid false positives on legitimate
# template bodies that use variable placeholders (e.g. ``${SLACK_TOKEN}``).
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
    (
        "aws_secret_access_key",
        re.compile(r"(?i)aws_secret_access_key\s*[=:]\s*['\"]?[A-Za-z0-9/+]{40}"),
    ),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("slack_token", re.compile(r"xox[baprs]-[0-9A-Za-z]{10,}")),
    ("github_token", re.compile(r"gh[pousr]_[0-9A-Za-z]{36}")),
)


@dataclass(frozen=True)
class Finding:
    """One security-scan hit: which pattern fired, and how seriously to take it."""

    name: str
    severity: str = SEVERITY_CRITICAL

    @property
    def blocking(self) -> bool:
        return self.severity == SEVERITY_CRITICAL


class SuppressionError(ValueError):
    """A suppression that cannot be honoured — stale, or naming no finding.

    A ``ValueError`` rather than a domain HTTP error because this module is pure;
    the publisher maps it onto ``TEMPLATE-004`` like every other conformance
    failure.
    """


def scan_findings(content: str | bytes) -> list[Finding]:
    """Scan ``content`` and return every finding (empty == clean)."""
    text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
    return [Finding(name=name) for name, pattern in _PATTERNS if pattern.search(text)]


def scan_for_secrets(content: str | bytes) -> list[str]:
    """Return the names of any credential patterns found in ``content`` (empty == clean).

    The original name-list shape, kept for the submission-time variable scan whose
    only question is "which patterns fired".
    """
    return [finding.name for finding in scan_findings(content)]


def apply_suppressions(
    findings: Iterable[Finding],
    suppressions: Iterable[object],
) -> tuple[list[Finding], list[dict[str, str]]]:
    """Split findings into (still blocking, suppressed-with-justification).

    Returns ``(blocking, applied)`` where ``applied`` is the list of
    ``{"finding", "justification"}`` records to persist on the release.

    Two refusals are deliberate rather than lenient:

    * **A suppression naming no current finding is refused**, not ignored. A stale
      suppression is a justification for nothing, and the day the scanner's pattern
      changes it becomes a landmine — the finding it *used* to cover comes back and
      the suppression silently re-arms. Refusing forces the manifest to say only
      true things.
    * **Suppression is by finding name, never blanket.** There is no "suppress all"
      spelling, so adding a new pattern to the scanner can never be pre-suppressed
      by existing manifests.
    """
    by_name = {}
    for suppression in suppressions or ():
        finding_name = str(getattr(suppression, "finding", "") or "")
        justification = str(getattr(suppression, "justification", "") or "")
        by_name[finding_name] = justification

    found_names = {finding.name for finding in findings}
    stale = sorted(set(by_name) - found_names)
    if stale:
        raise SuppressionError(
            "security suppressions name findings the scan did not produce: "
            + ", ".join(stale)
            + " — remove them; a justification for nothing is a landmine"
        )

    blocking: list[Finding] = []
    applied: list[dict[str, str]] = []
    for finding in findings:
        if finding.name in by_name:
            applied.append({"finding": finding.name, "justification": by_name[finding.name]})
        elif finding.blocking:
            blocking.append(finding)
    return blocking, applied
