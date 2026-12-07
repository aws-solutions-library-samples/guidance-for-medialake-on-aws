"""Run every conformance check against one harness and report (tasks 9.1, 9.4).

``run_conformance`` never stops at the first failure: an acceptance record needs the whole
picture. ``report.markdown()`` is the table a driver's ``acceptance.md`` cites. A driver's
harness is run in CI by ``driver_conformance/test_conformance.py`` (one test per check) and
by ``driver_conformance/test_sdk_reports.py`` (the report, written to
``$DRIVER_SDK_REPORT_DIR/<driver>.md`` when that is set).
"""

from __future__ import annotations

import sys
import traceback
from dataclasses import dataclass, field

from .checks import CHECKS
from .harness import ConformanceFailure, ConformanceHarness

__all__ = ["CheckResult", "ConformanceReport", "run_conformance"]


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class ConformanceReport:
    driver_id: str
    driver_version: str
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def failed(self) -> list[CheckResult]:
        return [r for r in self.results if not r.passed]

    def markdown(self) -> str:
        lines = [
            f"Driver SDK conformance: `{self.driver_id}` {self.driver_version}, "
            f"{sum(r.passed for r in self.results)}/{len(self.results)} checks pass.",
            "",
            "| Check | Result |",
            "|---|---|",
        ]
        for r in self.results:
            lines.append(f"| `{r.name}` | {'pass' if r.passed else 'FAIL: ' + r.detail} |")
        return "\n".join(lines)


def run_conformance(harness: ConformanceHarness) -> ConformanceReport:
    """Every check in :data:`CHECKS`, in order, against ``harness``."""
    report = ConformanceReport(harness.driver_id, harness.entry.version)
    for name, check in CHECKS.items():
        try:
            check(harness)
        except ConformanceFailure as exc:
            report.results.append(CheckResult(name, False, str(exc)))
        except BaseException as exc:  # noqa: BLE001 - a crash or hang the check let through
            detail = f"{type(exc).__name__}: {exc}"
            report.results.append(CheckResult(name, False, detail))
            traceback.print_exc(file=sys.stderr)
        else:
            report.results.append(CheckResult(name, True))
    return report
