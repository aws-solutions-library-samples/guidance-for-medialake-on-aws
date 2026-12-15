"""Architecture test: domain modules import no AWS SDK (boto3 / botocore)."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def _sdk_imports(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        found += [n for n in names if n.split(".")[0] in ("boto3", "botocore")]
    return found


def test_domain_modules_import_no_aws_sdk():
    offenders = {
        str(p.relative_to(SRC)): imports
        for p in SRC.glob("*/domain/**/*.py")
        if (imports := _sdk_imports(p))
    }
    assert offenders == {}
