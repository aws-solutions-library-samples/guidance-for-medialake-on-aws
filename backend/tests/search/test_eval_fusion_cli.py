"""`scripts/eval_fusion.py` runs end to end on a v2 spec.

The report reads parity, retrieval coverage and the Gate 4 verdicts. A local name in
`report` once shadowed `coverage()` and every real run crashed after scoring.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]


def _spec(tmp_path: pathlib.Path) -> pathlib.Path:
    channels = [
        {
            "channelId": "lex",
            "kind": "lexical",
            "projection": "asset",
            "hits": ["asset|a1", "asset|a2"],
        },
        {
            "channelId": "seg",
            "kind": "lexical",
            "projection": "segment",
            "hits": ["segment|a2|0|1", "segment|a1|0|1"],
        },
    ]
    spec = {
        "version": 2,
        "k": 10,
        "profileRevision": 4,
        "queries": [
            {
                "query": f"q{i}",
                "queryClass": "free-text",
                "judgmentScope": "asset",
                "channels": channels,
                "servedWeights": {"lex": 1.0, "seg": 1.0},
                "servedKeys": ["asset|a1", "asset|a2", "segment|a2|0|1", "segment|a1|0|1"],
                "profileRevision": 4,
                "judgments": {"a1": 3, "missing": 1},
            }
            for i in range(3)
        ],
    }
    path = tmp_path / "run.json"
    path.write_text(json.dumps(spec))
    return path


def test_the_report_prints_parity_coverage_and_the_gate(tmp_path):
    out = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "eval_fusion.py"), str(_spec(tmp_path))],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert "PARITY:" in out.stdout
    assert "RETRIEVAL COVERAGE: 3 judged queries miss relevant items in every lane" in out.stdout
    assert "GATE 4 (paired vs served):" in out.stdout
    assert out.stdout.rstrip().splitlines()[-1].startswith("RECOMMENDATION:")
