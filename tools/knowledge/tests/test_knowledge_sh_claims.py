"""knowledge.sh: a missing openwiki binary fails the claims check unless explicitly opted out.

A local check that skipped the claims (with a SKIP line easy to miss above "check passed")
let stale claims through to CI, where knowledge_check found them pipelines later.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/knowledge/knowledge.sh"


def _claims(**env: str) -> subprocess.CompletedProcess:
    full = {k: v for k, v in os.environ.items() if k != "KNOWLEDGE_REQUIRE_OPENWIKI"}
    full["OPENWIKI_BIN"] = "openwiki-not-installed-for-this-test"
    full.update(env)
    return subprocess.run(
        ["bash", str(SCRIPT), "claims"], cwd=REPO, env=full, capture_output=True, text=True
    )


def test_missing_openwiki_fails_by_default_with_the_install_command():
    result = _claims()
    assert result.returncode != 0
    assert "npm install -g openwiki@0.7.1" in result.stdout
    assert "KNOWLEDGE_REQUIRE_OPENWIKI=0" in result.stdout


def test_explicit_opt_out_passes_but_says_claims_were_not_checked():
    result = _claims(KNOWLEDGE_REQUIRE_OPENWIKI="0")
    assert result.returncode == 0
    assert "WARNING" in result.stdout
    assert "NOT checked" in result.stdout
