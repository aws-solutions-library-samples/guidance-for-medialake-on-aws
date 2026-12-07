#!/usr/bin/env python3
"""Generate cicd/medialake.yaml from cicd/medialake-advanced.yaml.

Existing-VPC design. The two pipeline
templates are identical except for the advanced networking parameters, so only the
advanced one is edited. In it:

* lines from ``# >>> advanced`` to ``# <<< advanced`` exist only in the advanced
  template;
* lines from ``# >>> simple`` to ``# <<< simple`` are written ``#S <line>`` and exist
  only, uncommented, in the simple template.

Usage::

    python3 scripts/build-cicd-templates.py           # write cicd/medialake.yaml
    python3 scripts/build-cicd-templates.py --check   # exit 1 if it is out of date
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADVANCED = REPO / "cicd" / "medialake-advanced.yaml"
SIMPLE = REPO / "cicd" / "medialake.yaml"

_MARKER = re.compile(r"^\s*# (>>>|<<<) (advanced|simple)\s*$")
_GENERATED_NOTE = (
    "# GENERATED from cicd/medialake-advanced.yaml by scripts/build-cicd-templates.py.\n"
    "# Do not edit; edit medialake-advanced.yaml and rerun the script.\n"
)


class MarkerError(ValueError):
    pass


def render(source: str, variant: str) -> str:
    """The ``variant`` (``simple`` or ``advanced``) of the marked ``source``."""
    if variant not in ("simple", "advanced"):
        raise ValueError(variant)
    out: list[str] = []
    region: str | None = None
    for number, line in enumerate(source.splitlines(keepends=True), start=1):
        match = _MARKER.match(line)
        if match:
            edge, kind = match.groups()
            if edge == ">>>":
                if region is not None:
                    raise MarkerError(f"line {number}: '{kind}' region opened inside '{region}'")
                region = kind
            else:
                if region != kind:
                    raise MarkerError(f"line {number}: closes '{kind}' but '{region}' is open")
                region = None
            continue
        if region == "advanced":
            if variant == "advanced":
                out.append(line)
        elif region == "simple":
            if not line.startswith("#S "):
                raise MarkerError(f"line {number}: simple-only lines must start with '#S '")
            if variant == "simple":
                out.append(line[3:])
        else:
            out.append(line)
    if region is not None:
        raise MarkerError(f"'{region}' region is never closed")
    text = "".join(out)
    if variant == "simple":
        lines = text.splitlines(keepends=True)
        while lines and lines[0].startswith("#"):
            lines.pop(0)
        text = _GENERATED_NOTE + "".join(lines)
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="fail if medialake.yaml is stale")
    args = parser.parse_args(argv)
    wanted = render(ADVANCED.read_text(encoding="utf-8"), "simple")
    if args.check:
        if SIMPLE.read_text(encoding="utf-8") != wanted:
            print(
                f"{SIMPLE.relative_to(REPO)} is out of date with {ADVANCED.relative_to(REPO)}. "
                "Run: python3 scripts/build-cicd-templates.py",
                file=sys.stderr,
            )
            return 1
        print(f"{SIMPLE.relative_to(REPO)} is up to date")
        return 0
    SIMPLE.write_text(wanted, encoding="utf-8")
    print(f"wrote {SIMPLE.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
