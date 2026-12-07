#!/usr/bin/env python3
"""Score a recorded search run: profile-weighted fusion versus router-weighted.

    python scripts/eval_intent_router.py backend/tests/search/fixtures/intent_router_run.json

WHAT A GREEN RUN OF THIS DOES AND DOES NOT PROVE
================================================

It reports how far the router moves the ordering, which is available from recorded
data alone. It reports nDCG/MRR only for queries carrying relevance judgments, and
says so loudly when none do — see ``domain.evaluation``. An unjudged run is a
description of movement, not a verdict, and this exits 0 with that stated rather than
implying a measurement it did not make.

Exit codes:

* ``0`` — scored, and either unjudged (verdict states so) or no regression.
* ``1`` — the spec is malformed, or a judged run REGRESSED on mean nDCG. The regression
  case is an exit code rather than a printed warning so this can gate a pipeline.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

# The evaluation code lives in the search domain, so a scored run drives the same
# functions the service runs rather than a copy that could drift.
sys.path.insert(
    0, str(pathlib.Path(__file__).resolve().parent.parent / "backend" / "src" / "search")
)

from domain.eval_run import (  # noqa: E402  — must follow the sys.path insert
    RunSpecError,
    judgment_coverage,
    parse_run,
    score_run,
)
from domain.evaluation import summarize  # noqa: E402


def _fmt(value: object) -> str:
    """Format a metric, keeping ``None`` visibly unmeasured rather than blank or zero."""
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def report(run, comparisons) -> str:
    coverage = judgment_coverage(run)
    summary = summarize(comparisons)
    lines: list[str] = []

    if run.notes:
        lines += [run.notes, ""]

    # Coverage FIRST. It decides whether anything below is a verdict.
    lines += [
        "JUDGMENT COVERAGE",
        f"  queries          {coverage['queries']}",
        f"  judged           {coverage['judged']}",
        f"  unjudged         {coverage['unjudged']}",
        "",
        f"ORDERING DIVERGENCE (k={run.k})   -- always available",
        f"  mean top-k overlap    {_fmt(summary['meanTopKOverlap'])}",
        f"  mean displacement     {_fmt(summary['meanDisplacement'])}",
        f"  top result changed    {summary['topResultChanged']} of {summary['queries']}",
        f"  inert queries         {summary['inertQueries']} of {summary['queries']}",
        "",
        "RANKING QUALITY   -- judged queries only",
        f"  mean nDCG gain        {_fmt(summary.get('meanNdcgGain'))}",
        f"  baseline mean nDCG    {_fmt(summary.get('meanBaselineNdcg'))}",
        f"  candidate mean nDCG   {_fmt(summary.get('meanCandidateNdcg'))}",
        f"  improved / regressed  {_fmt(summary.get('improved'))} / {_fmt(summary.get('regressed'))}",
        "",
        "PER QUERY",
    ]

    for c in comparisons:
        flag = "inert" if c.delta.is_inert else "moved"
        lines.append(
            f"  [{flag}] {c.query!r}\n"
            f"      source={c.context['weightSource']} (baseline={c.context['baselineWeightSource']})"
            f" overlap={_fmt(c.delta.top_k_overlap)}"
            f" meanDisp={_fmt(c.delta.mean_displacement)}"
            f" top1Changed={c.delta.top_result_changed}\n"
            f"      nDCG {_fmt(c.baseline_ndcg)} -> {_fmt(c.candidate_ndcg)}"
            f"  gain={_fmt(c.ndcg_gain)}"
        )
        if c.context["degradations"]:
            lines.append(f"      degradations: {c.context['degradations']}")
        if c.context["skippedReason"]:
            lines.append(f"      router NOT applied: {c.context['skippedReason']}")

    if "verdict" in summary:
        lines += ["", f"VERDICT: {summary['verdict']}"]

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__ or "")
    parser.add_argument("spec", type=pathlib.Path, help="Run spec JSON file")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the machine-readable summary instead of the report",
    )
    args = parser.parse_args(argv)

    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"cannot read run spec {args.spec}: {exc}", file=sys.stderr)
        return 1

    try:
        run = parse_run(spec)
    except RunSpecError as exc:
        # Loud and non-zero. A spec that parsed *almost* right would score a fusion
        # that never happened, and the numbers would look real.
        print(f"invalid run spec: {exc}", file=sys.stderr)
        return 1

    comparisons = score_run(run)
    summary = summarize(comparisons)

    if args.json:
        print(json.dumps({"summary": summary, "coverage": judgment_coverage(run)}, indent=2))
    else:
        print(report(run, comparisons))

    gain = summary.get("meanNdcgGain")
    if gain is not None and gain < 0:
        print(
            f"\nREGRESSION: mean nDCG gain {gain:.4f} is negative — the router ranked the "
            f"judged queries WORSE than the profile's static weights.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI entry
    raise SystemExit(main())
