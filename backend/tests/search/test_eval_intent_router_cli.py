"""Tests for the eval CLI.

Split deliberately by what each style can actually establish:

* ONE subprocess test, for the ``sys.path`` insert. That is the thing most likely to
  break in this script — it reaches from the repo root into ``backend/src/search`` so
  the harness drives the real domain code — and an in-process test cannot exercise it,
  because the search package is already importable there.
* Everything else in-process via ``main(argv)``. Each subprocess spawn re-imports the
  domain (pydantic schema build), and under xdist that cost is multiplied by the worker
  count; twelve of them turned a 4-second file into a 90-second one for no extra
  coverage.

The exit codes are the contract worth pinning: they are what lets this gate a
pipeline, and a script printing "REGRESSION" while exiting 0 would be worse than one
printing nothing.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "eval_intent_router.py"
FIXTURE = REPO_ROOT / "backend" / "tests" / "search" / "fixtures" / "intent_router_run.json"


def _load_cli():
    """Import the script by path — it is a script, not an installed module."""
    spec = importlib.util.spec_from_file_location("eval_intent_router_cli", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cli():
    return _load_cli()


@pytest.fixture
def base_spec() -> dict:
    return json.loads(FIXTURE.read_text())


def _write(tmp_path: pathlib.Path, spec: dict) -> pathlib.Path:
    path = tmp_path / "run.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


class TestItRunsAsAScript:
    """The one subprocess test: proves the sys.path insert actually works."""

    def test_the_committed_fixture_scores_from_the_repo_root(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(FIXTURE)],
            capture_output=True,
            text=True,
            check=False,
            cwd=REPO_ROOT,
        )
        assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        assert "JUDGMENT COVERAGE" in result.stdout
        # If the sys.path insert were wrong this would be an ImportError, so a clean
        # run IS the assertion. Checking a real metric confirms it scored, not just
        # imported.
        assert "ORDERING DIVERGENCE" in result.stdout


class TestTheReport:
    def test_it_leads_with_judgment_coverage(self, cli, capsys):
        """Coverage first, because it decides whether anything below is a verdict."""
        assert cli.main([str(FIXTURE)]) == 0
        out = capsys.readouterr().out
        assert out.index("JUDGMENT COVERAGE") < out.index("ORDERING DIVERGENCE")
        assert out.index("ORDERING DIVERGENCE") < out.index("RANKING QUALITY")

    def test_unjudged_queries_print_n_a_and_never_a_zero(self, cli, capsys):
        """`0.0000` in an unjudged row would read as a measured null result."""
        cli.main([str(FIXTURE)])
        out = capsys.readouterr().out
        unjudged = [line for line in out.splitlines() if "gain=n/a" in line]
        assert unjudged, "the fixture should contain unjudged queries"
        for line in unjudged:
            assert "n/a -> n/a" in line

    def test_it_names_the_inert_query(self, cli, capsys):
        cli.main([str(FIXTURE)])
        assert "[inert]" in capsys.readouterr().out

    def test_it_reports_the_weight_source_for_each_query(self, cli, capsys):
        """So a reader can see the router was actually applied, not silently skipped."""
        cli.main([str(FIXTURE)])
        out = capsys.readouterr().out
        assert "source=router (baseline=profile)" in out

    def test_json_mode_emits_parseable_output(self, cli, capsys):
        assert cli.main([str(FIXTURE), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["coverage"]["queries"] == 4
        assert "meanTopKOverlap" in payload["summary"]


class TestExitCodes:
    def test_a_malformed_spec_exits_one_and_says_why(self, cli, capsys, tmp_path, base_spec):
        base_spec["queries"][0]["judgements"] = {"a": 1}  # British spelling; real trap
        assert cli.main([str(_write(tmp_path, base_spec))]) == 1
        err = capsys.readouterr().err
        assert "invalid run spec" in err
        assert "unknown key" in err

    def test_unparseable_json_exits_one(self, cli, capsys, tmp_path):
        path = tmp_path / "run.json"
        path.write_text("{not json", encoding="utf-8")
        assert cli.main([str(path)]) == 1
        assert "cannot read run spec" in capsys.readouterr().err

    def test_a_missing_file_exits_one(self, cli, capsys, tmp_path):
        assert cli.main([str(tmp_path / "absent.json")]) == 1
        assert "cannot read run spec" in capsys.readouterr().err

    def test_an_unjudged_run_exits_zero_with_the_refusal(self, cli, capsys, tmp_path, base_spec):
        """Not an error. "We cannot score this" is a legitimate, complete answer."""
        for query in base_spec["queries"]:
            query.pop("judgments", None)
        assert cli.main([str(_write(tmp_path, base_spec))]) == 0
        out = capsys.readouterr().out
        assert "NOT SCORED" in out
        assert "Do not enable on this evidence" in out

    def test_a_regression_exits_one(self, cli, capsys, tmp_path, base_spec):
        """The gate. Judgments reward exactly what the router demotes.

        Exit 1 rather than a printed warning is the whole reason this is scriptable: a
        pipeline that ran it and ignored the outcome would provide no protection.
        """
        base_spec["queries"] = [
            {
                "query": "invert me",
                "profileWeights": {"vec": 1.0, "lex": 1.0},
                "routerModalityWeights": {"visual": 0.95, "metadata": 0.05},
                "channels": [
                    {
                        "channelId": "vec",
                        "kind": "vector",
                        "projection": "asset",
                        "representationIds": ["visual"],
                        "hits": ["visual-hit", "visual-2"],
                    },
                    {
                        "channelId": "lex",
                        "kind": "lexical",
                        "projection": "asset",
                        "hits": ["lexical-hit", "lexical-2"],
                    },
                ],
                "judgments": {"lexical-hit": 3, "lexical-2": 3},
            }
        ]
        assert cli.main([str(_write(tmp_path, base_spec))]) == 1
        err = capsys.readouterr().err
        assert "REGRESSION" in err
        assert "ranked the judged queries WORSE" in err

    def test_an_improvement_exits_zero(self, cli, capsys, tmp_path, base_spec):
        """The mirror of the regression test, so exit 1 is not simply always returned
        for a judged run."""
        base_spec["queries"] = [
            {
                "query": "reward the router",
                "profileWeights": {"vec": 1.0, "lex": 1.0},
                "routerModalityWeights": {"visual": 0.95, "metadata": 0.05},
                "channels": [
                    {
                        "channelId": "vec",
                        "kind": "vector",
                        "projection": "asset",
                        "representationIds": ["visual"],
                        "hits": ["visual-hit", "visual-2"],
                    },
                    {
                        "channelId": "lex",
                        "kind": "lexical",
                        "projection": "asset",
                        "hits": ["lexical-hit", "lexical-2"],
                    },
                ],
                "judgments": {"visual-hit": 3, "visual-2": 3},
            }
        ]
        assert cli.main([str(_write(tmp_path, base_spec))]) == 0
        assert "REGRESSION" not in capsys.readouterr().err
