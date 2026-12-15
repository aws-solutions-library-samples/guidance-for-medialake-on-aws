"""No Collections handler lets Powertools put a return value into the X-Ray segment.

A list response (up to a page of collections or items) is far larger than the 64 KB a segment
document may be. The daemon refuses the datagram ("Message too long") and the whole trace is
lost, with a traceback in the function's log. Every traced function therefore opts out of
response capture; the middleware puts a redacted, size-capped summary in instead.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "collections"
_TRACED = re.compile(r"@\s*tracer\.capture_(method|lambda_handler)\b(?!\(capture_response=False\))")


def test_every_traced_function_opts_out_of_response_capture():
    offenders = [
        f"{path.relative_to(SRC)}:{number}"
        for path in sorted(SRC.rglob("*.py"))
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if _TRACED.search(line)
    ]
    assert offenders == []
