#!/usr/bin/env python3
"""Entry point: ``python scripts/lint-extensions.py [--strict] [--gates G1,G2] [--gen-schemas]``.

See ``scripts/extlint/cli.py``. Run through backend's uv env for pydantic + pyyaml:

    cd backend && uv run --extra dev python ../scripts/lint-extensions.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from extlint.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
