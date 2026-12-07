#!/usr/bin/env python3
"""Render extensions/models/huggingface-catalog.yaml for the Models Service.

Writes backend/src/models/domain/huggingface-catalog.generated.json. Extension lint gate
G21 fails when the committed JSON differs from what this writes.

    python3 scripts/model_runtime/render_hf_catalog.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from extlint import common  # noqa: E402


def main() -> int:
    hf = common.runtime_models()["hf_catalog"]
    catalog = hf.load_catalog(ROOT / hf.CATALOG_RELATIVE_PATH)
    out = ROOT / hf.GENERATED_RELATIVE_PATH
    out.write_text(hf.render(catalog), encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
