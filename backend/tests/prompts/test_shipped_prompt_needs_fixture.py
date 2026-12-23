"""The Models portability fixture is current.

``tools/gen_shipped_prompt_needs.py`` derives what every shipped prompt needs from a
model, with the compiler's own ``derive_needs``, into a JSON fixture the Models suite
runs its fit check over. A stale fixture would let a shipped prompt drift away from the
model its built-in alias points at without any test noticing, so the fixture is held
to the generator's output here.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_GENERATOR = _REPO / "tools" / "gen_shipped_prompt_needs.py"
_FIXTURE = (
    _REPO / "backend" / "src" / "models" / "__tests__" / "fixtures" / "shipped-prompt-needs.json"
)


def test_the_fixture_matches_the_generator() -> None:
    result = subprocess.run(
        [sys.executable, str(_GENERATOR), "--check"],
        capture_output=True,
        text=True,
        check=False,
        cwd=_REPO,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_maintained_shipped_prompt_recommends_a_built_in_alias() -> None:
    data = json.loads(_FIXTURE.read_text())
    aliases = set(data["aliases"])
    for slug, prompt in data["prompts"].items():
        recommended = (prompt.get("recommended") or {}).get("alias")
        assert recommended in aliases, f"{slug} recommends {recommended!r}, not a built-in alias"
