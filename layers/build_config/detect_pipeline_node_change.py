"""Pipeline-node source hash CLI used by ``buildspec-pipeline-nodes.yml``.

Invoked by the CodeBuild buildspec once per node version to compute a
deterministic 12-character SHA-256 digest of the node's ``src/`` directory.
The buildspec compares the output to the previously stored ``source-hash``
SSM parameter and skips the rebuild when they match.

Usage::

    python detect_pipeline_node_change.py --source-path extensions/nodes/send-email/1.0.0/src

Rebuilds skip when source is unchanged.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow the module to be importable from the same directory regardless of how
# CodeBuild invokes it (direct file path vs. ``python -m``).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hash_layers import compute_pipeline_node_hash


def main() -> int:
    """Parse args, compute the hash, print it to stdout."""
    parser = argparse.ArgumentParser(description="Hash a pipeline-node src/ directory")
    parser.add_argument(
        "--source-path",
        required=True,
        help="Path to the node's src/ directory (e.g. extensions/nodes/<id>/<version>/src)",
    )
    parser.add_argument(
        "--extra-path",
        action="append",
        default=[],
        help=(
            "Additional directory baked into the built artifact (repeatable). "
            "Container nodes COPY shared sources (e.g. the node_middleware "
            "layer) into the image, so those trees must invalidate the hash."
        ),
    )
    args = parser.parse_args()
    # Printed without a trailing newline so the shell can capture it directly.
    print(
        compute_pipeline_node_hash(args.source_path, extra_paths=args.extra_path),
        end="",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
