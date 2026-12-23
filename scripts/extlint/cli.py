"""``python -m extlint`` — static gates over ``extensions/``.

    python scripts/lint-extensions.py            # findings fail (exit 1)
    python scripts/lint-extensions.py --warn     # report only (exit 0)
    python scripts/lint-extensions.py --gates G1,G2 --verbose
    python scripts/lint-extensions.py --gen-schemas   # write generated docs

No AWS, no network. Needs pydantic + pyyaml (run through ``backend``'s uv env:
``cd backend && uv run --extra dev python ../scripts/lint-extensions.py``).

Failing is the default (task 28 flipped it once the tree was compliant); ``--warn``
is for exploring a tree that is not.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Callable

from . import common
from .common import GateResult
from .g_shared_node_source import gate_g28_shared_source
from .gates_blocks import gate_g17_blocks
from .gates_compute import gate_g27_compute
from .gates_derivations import gate_g6_derivations
from .gates_docs import gate_g7_docs, gate_g13_doc_coverage, gate_g24_presentation
from .gates_durable import gate_g16_durable_state
from .gates_guide import gate_g12_doc_examples
from .gates_handles import gate_g15_handles
from .gates_identity import gate_g5_identity
from .gates_images import gate_g20_base_image_lock
from .gates_map import gate_g18_map_runtime
from .gates_models import (
    gate_g21_model_packages,
    gate_g22_huggingface_catalog,
    gate_g23_test_sets,
)
from .gates_nodes import gate_g4_parameters
from .gates_presentation import gate_g25_sections, gate_g26_ports
from .gates_ranges import gate_g10_ranges, gate_g14_node_dep_freshness
from .gates_release import (
    Context,
    gate_g1_structure,
    gate_g2_monotonic,
    gate_g3_plausible,
    gate_g8_anti_regression,
    gate_g9_semver,
    gate_g11_generated,
    write_generated_docs,
)
from .gates_retired import gate_g19_retired
from .gates_spaces import gate_g29_spaces

Gate = Callable[[Context], GateResult]

#: Ordered registry. Later tasks append G4–G7, G9, G10, G12–G14 here.
GATES: dict[str, Gate] = {
    "G1": gate_g1_structure,
    "G2": gate_g2_monotonic,
    "G3": gate_g3_plausible,
    "G4": gate_g4_parameters,
    "G5": gate_g5_identity,
    "G6": gate_g6_derivations,
    "G7": gate_g7_docs,
    "G8": gate_g8_anti_regression,
    "G9": gate_g9_semver,
    "G10": gate_g10_ranges,
    "G11": gate_g11_generated,
    "G12": gate_g12_doc_examples,
    "G13": gate_g13_doc_coverage,
    "G14": gate_g14_node_dep_freshness,
    "G15": gate_g15_handles,
    "G16": gate_g16_durable_state,
    "G17": gate_g17_blocks,
    "G18": gate_g18_map_runtime,
    "G19": gate_g19_retired,
    "G20": gate_g20_base_image_lock,
    "G21": gate_g21_model_packages,
    "G22": gate_g22_huggingface_catalog,
    "G23": gate_g23_test_sets,
    "G24": gate_g24_presentation,
    "G25": gate_g25_sections,
    "G26": gate_g26_ports,
    "G27": gate_g27_compute,
    "G28": gate_g28_shared_source,
    "G29": gate_g29_spaces,
}

#: G1 must run first: it parses the records the date gates read.
ORDER = [
    "G1",
    "G2",
    "G3",
    "G4",
    "G5",
    "G6",
    "G7",
    "G8",
    "G9",
    "G10",
    "G11",
    "G12",
    "G13",
    "G14",
    "G15",
    "G16",
    "G17",
    "G18",
    "G19",
    "G20",
    "G21",
    "G22",
    "G23",
    "G24",
    "G25",
    "G26",
    "G27",
    "G28",
    "G29",
]


def run(gates: list[str], *, verbose: bool, max_per_gate: int) -> list[GateResult]:
    ctx = Context.build(common.EXTENSIONS)
    results: list[GateResult] = []
    for gid in ORDER:
        if gid not in gates:
            continue
        results.append(GATES[gid](ctx))

    for res in results:
        status = "ok  " if res.ok else "WARN"
        print(
            f"{status} {res.gate:<4} {res.title}  [{res.checked} checked, {len(res.findings)} finding(s)]"
            + (f"\n       ↳ {res.note}" if res.note else "")
        )
        if res.findings:
            shown = res.findings if verbose else res.findings[:max_per_gate]
            for f in shown:
                print(f"       {f}")
            hidden = len(res.findings) - len(shown)
            if hidden > 0:
                by_msg = Counter(f.message.split(";")[0][:60] for f in res.findings)
                print(f"       … {hidden} more (use --verbose). Top causes:")
                for msg, n in by_msg.most_common(3):
                    print(f"         {n:4d} × {msg}")
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lint-extensions", description=__doc__.split("\n\n")[0])
    ap.add_argument("--strict", action="store_true", help="exit 1 on any finding (the default)")
    ap.add_argument("--warn", action="store_true", help="report findings but exit 0")
    ap.add_argument("--gates", default=",".join(ORDER), help="comma-separated gate ids to run")
    ap.add_argument("--verbose", action="store_true", help="print every finding")
    ap.add_argument(
        "--max-per-gate",
        type=int,
        default=8,
        help="findings to print per gate when not verbose",
    )
    ap.add_argument(
        "--gen-schemas",
        action="store_true",
        help="write the generated schema docs and exit",
    )
    args = ap.parse_args(argv)

    if args.gen_schemas:
        for p in write_generated_docs():
            print(f"wrote {common.rel(p)}")
        return 0

    wanted = [g.strip().upper() for g in args.gates.split(",") if g.strip()]
    unknown = [g for g in wanted if g not in GATES]
    if unknown:
        print(f"unknown gate(s): {unknown}; known: {list(GATES)}", file=sys.stderr)
        return 2

    results = run(wanted, verbose=args.verbose, max_per_gate=args.max_per_gate)
    failing = [r.gate for r in results if not r.ok]
    if failing:
        strict = not args.warn
        mode = "FAIL" if strict else "warn-only"
        print(f"\n{len(failing)} gate(s) with findings: {', '.join(failing)} ({mode})")
        return 1 if strict else 0
    print("\nall gates clean")
    return 0
