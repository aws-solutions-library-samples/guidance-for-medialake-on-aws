#!/usr/bin/env python3
"""Print one line per pip-audit advisory that has a fix version.

Usage: pip-audit-fixable.py <requirements file> <pip-audit JSON report>

pip-audit's JSON carries no severity, so this lists every advisory with a fix; the
scheduled Trivy job reports the same requirement files filtered to HIGH and CRITICAL.
"""

from __future__ import annotations

import json
import sys


def fixable(report: dict | list) -> list[str]:
    deps = report["dependencies"] if isinstance(report, dict) else report
    return [
        f"{dep['name']}=={dep.get('version', '?')}  {vuln['id']}  fix: {', '.join(vuln['fix_versions'])}"
        for dep in deps
        for vuln in dep.get("vulns", [])
        if vuln.get("fix_versions")
    ]


def main() -> int:
    requirements, path = sys.argv[1], sys.argv[2]
    with open(path) as fh:
        rows = fixable(json.load(fh))
    for row in rows:
        print(f"{requirements}: {row}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
