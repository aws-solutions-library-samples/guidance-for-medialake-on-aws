"""Write ``golden-digests.json`` from the 1.0.0 worker: ``python make_golden.py ../../../1.0.0``.

The digests are what 1.0.0 did for every recorded scenario (return values, errors, every AWS
and Asset Service call in order, structured logs and metrics). The 1.1.0 worker must
reproduce them, so this file is regenerated only from 1.0.0, never from 1.1.0.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROFILES = ("classic", "v2bus", "checksum")


def run(version_root: Path, profile: str) -> dict:
    out = subprocess.run(
        [sys.executable, str(HERE / "run_version.py"), str(version_root), profile],
        check=True,
        capture_output=True,
        text=True,
        # A clean environment, except PYTHONPATH: the connector build puts the worker's
        # dependencies there (package/, test-deps/), not in the interpreter.
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1",
            **({"PYTHONPATH": os.environ["PYTHONPATH"]} if os.environ.get("PYTHONPATH") else {}),
        },
    ).stdout
    return json.loads(out)


#: The libraries whose output (log lines, error text) the digests take in.
_FINGERPRINT_PACKAGES = ("aws-lambda-powertools", "boto3", "botocore", "pydantic")
ENVIRONMENT_FILE = HERE / "golden-environment.json"


def environment_fingerprint() -> dict[str, str]:
    """The interpreter and library versions a run's output depends on.

    The golden digests hold log and error text, which these change, so a digest is only
    comparable on the environment that recorded it. The live 1.0.0 comparison has no such
    limit: both versions run on the same interpreter.
    """
    from importlib import metadata  # noqa: PLC0415

    out = {"python": ".".join(map(str, sys.version_info[:2]))}
    for name in _FINGERPRINT_PACKAGES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = ""
    return out


def digests(doc: dict) -> dict[str, str]:
    return {
        s["name"]: hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest()
        for s in doc["scenarios"]
    }


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    golden = {p: digests(run(root, p)) for p in PROFILES}
    (HERE / "golden-digests.json").write_text(json.dumps(golden, indent=1, sort_keys=True) + "\n")
    ENVIRONMENT_FILE.write_text(json.dumps(environment_fingerprint(), indent=1, sort_keys=True) + "\n")
    print({p: len(v) for p, v in golden.items()})
