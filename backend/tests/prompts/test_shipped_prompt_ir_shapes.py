"""Every shipped prompt README records the IR shape the real renderer produces.

``tools/gen_shipped_prompt_ir.py`` drives each prompt's newest version through
``domain.renderer.render`` with placeholder values and writes the shape between
``ir-shape`` markers in the prompt's README. A body edit that changes the shape without
the README following it fails here.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_GENERATOR = _REPO / "tools" / "gen_shipped_prompt_ir.py"


def test_every_readme_carries_the_current_rendered_shape() -> None:
    result = subprocess.run(
        [sys.executable, str(_GENERATOR), "--check"],
        capture_output=True,
        text=True,
        check=False,
        cwd=_REPO,
    )
    assert result.returncode == 0, result.stdout + result.stderr
