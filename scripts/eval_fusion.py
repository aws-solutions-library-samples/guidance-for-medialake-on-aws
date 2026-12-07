#!/usr/bin/env python3
"""Compare fusion variants on a judged run, per query class.

    python scripts/eval_fusion.py <run-spec.json> [--alphas 0.3,0.5,0.7] [--min-judged 10] [--json]

For every judged query the spec carries, scores each channel alone, plain RRF, the
profile's weighted RRF (the shipping default) and the convex combination over normalized
scores at each lexical share in ``--alphas`` — all through the fusers the service runs
(``domain.fusion``). Reports mean nDCG@k and MRR overall AND per ``queryClass``, with
wins/losses against the default, and ends with one line the gate can act on.

What a green run proves: only what its judged set covers. Unjudged queries are counted
and reported as unmeasured, never scored. A capture recorded without ``rankedScores``
cannot score the convex path and says so (``noScores``).

Exit codes: 0 scored; 1 malformed spec.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(
    0,
    str(pathlib.Path(__file__).resolve().parent.parent / "backend" / "src" / "search"),
)

from domain.eval_run import RunSpecError, judgment_coverage, parse_run  # noqa: E402
from domain.fusion_eval import (  # noqa: E402
    BASELINE,
    DEFAULT_ALPHAS,
    coverage,
    gate,
    parity,
    recommendation,
    score_variants,
    summarize_variants,
)


def _fmt(value: object) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def report(run, results, summary, min_judged: int) -> str:
    lines: list[str] = []
    if run.notes:
        lines += [run.notes, ""]
    judged_summary = judgment_coverage(run)
    lines.append(
        f"{len(run.queries)} queries, {judged_summary.get('judged', 0)} judged, k={run.k}"
    )
    classes = sorted(c for c in summary if c != "*")
    for cls in ["*", *classes]:
        rows = summary[cls]
        judged = next((r.judged for r in rows if r.variant == "served"), 0)
        lines += ["", f"== {'overall' if cls == '*' else cls}  ({judged} judged) =="]
        lines.append(
            f"{'variant':<20} {'nDCG@k':>8} {'served':>8} {'MRR':>8} {'n':>3} {'win':>4} {'loss':>5} {'n/a':>4}"
        )
        for r in rows:
            lines.append(
                f"{r.variant:<20} {_fmt(r.mean_ndcg):>8} {_fmt(r.default_mean_ndcg):>8} "
                f"{_fmt(r.mean_mrr):>8} {r.judged:>3} {r.wins_vs_default:>4} "
                f"{r.losses_vs_default:>5} {r.unmeasured:>4}"
            )
    unmeasured = [r.query for r in results if all(v.ndcg is None for v in r.scores)]
    if unmeasured:
        lines += [
            "",
            f"unmeasured (no judgments): {len(unmeasured)} — "
            + ", ".join(unmeasured[:8]),
        ]
    checks = parity(run)
    recorded = [c for c in checks if c.matches is not None]
    failed = [c for c in recorded if c.matches is False]
    lines += [
        "",
        f"PARITY: {len(recorded) - len(failed)}/{len(recorded)} replayed queries reproduce the "
        f"served order ({len(checks) - len(recorded)} have no recorded served order)",
    ]
    for c in failed:
        lines.append(f"  differs at position {c.first_difference}: {c.query}")
    gaps = [row for row in coverage(run) if row["missingFromAllChannels"]]
    lines += [
        "",
        f"RETRIEVAL COVERAGE: {len(gaps)} judged queries miss relevant items in every lane",
    ]
    for row in gaps:
        lines.append(
            f"  [{row['queryClass']}] {row['query']}: "
            f"{len(row['missingFromAllChannels'])}/{row['relevant']} missing"
        )
    lines += ["", "GATE 4 (paired vs served):"]
    variants = sorted(
        {v.variant for r in results for v in r.scores if v.variant != BASELINE}
        - {
            v
            for v in {x.variant for r in results for x in r.scores}
            if v.startswith("channel:")
        }
    )
    for name in variants:
        verdict = gate(results, name, min_judged=min_judged)
        o = verdict.overall
        stats = (
            f"delta {o.mean_delta:+.4f} CI [{o.ci_low:+.4f}, {o.ci_high:+.4f}] "
            f"W/L {o.wins}/{o.losses} p={o.sign_p if o.sign_p is None else round(o.sign_p, 4)}"
            if o is not None and o.mean_delta is not None
            else "not computable"
        )
        lines.append(f"  {'PASS' if verdict.passed else 'fail'}  {name:<18} {stats}")
        for reason in verdict.reasons:
            lines.append(f"        - {reason}")
    lines += ["", f"RECOMMENDATION: {recommendation(results, min_judged=min_judged)}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__ or "")
    parser.add_argument("spec", type=pathlib.Path, help="Run spec JSON file")
    parser.add_argument("--alphas", default=",".join(f"{a:g}" for a in DEFAULT_ALPHAS))
    parser.add_argument("--min-judged", type=int, default=10)
    parser.add_argument("--json", action="store_true", help="Machine-readable output")
    args = parser.parse_args(argv)

    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"cannot read run spec {args.spec}: {exc}", file=sys.stderr)
        return 1
    try:
        run = parse_run(spec)
        alphas = tuple(float(a) for a in args.alphas.split(",") if a.strip())
    except (RunSpecError, ValueError) as exc:
        print(f"invalid run spec: {exc}", file=sys.stderr)
        return 1

    results = score_variants(run, alphas=alphas)
    summary = summarize_variants(results)
    if args.json:
        print(
            json.dumps(
                {
                    "judgmentCoverage": judgment_coverage(run),
                    "summary": {
                        cls: [r.__dict__ for r in rows] for cls, rows in summary.items()
                    },
                    "queries": [
                        {
                            "query": r.query,
                            "queryClass": r.query_class,
                            "scores": [v.__dict__ for v in r.scores],
                        }
                        for r in results
                    ],
                    "parity": [c.__dict__ for c in parity(run)],
                    "coverage": coverage(run),
                    "recommendation": recommendation(
                        results, min_judged=args.min_judged
                    ),
                },
                indent=2,
            )
        )
    else:
        print(report(run, results, summary, args.min_judged))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
