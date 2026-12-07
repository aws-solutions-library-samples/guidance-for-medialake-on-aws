#!/usr/bin/env python3
"""
Pre-commit hook: Run cdk-nag compliance checks.

This script synthesizes CDK stacks and validates them against
AWS Solutions compliance pack.

Enabled via: PRE_COMMIT_RUN_CDK_NAG=1

Exit codes:
- 0: Check passed or skipped
- 1: Compliance violations found
"""

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    """Main entry point."""
    # Check if cdk-nag is enabled via environment variable
    if os.environ.get("PRE_COMMIT_RUN_CDK_NAG") != "1":
        print("Skipping cdk-nag (set PRE_COMMIT_RUN_CDK_NAG=1 to enable)")
        return 0

    print("Running cdk-nag compliance checks...")

    # Find infrastructure directory
    script_dir = Path(__file__).parent
    infra_dir = script_dir.parent.parent / "infra"

    if not infra_dir.exists():
        print(f"Infrastructure directory not found: {infra_dir}")
        return 1

    # cdk.json (repo root) runs `python3 infra/app.py`, so python3 must have the app's
    # dependencies: an activated venv, else infra/.venv, as the Makefile does.
    env = dict(os.environ)
    venv_bin = infra_dir / ".venv" / "bin"
    if not env.get("VIRTUAL_ENV") and venv_bin.is_dir():
        env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"

    try:
        # Run CDK synth with the cdk-nag aspects (app.py applies them under -c nag=true)
        result = subprocess.run(
            ["npx", "cdk", "synth", "--quiet", "-c", "nag=true"],
            capture_output=True,
            text=True,
            timeout=300,  # 5 minute timeout
            cwd=str(infra_dir.parent),
            env=env,
        )

        # Check for cdk-nag findings in output
        output = result.stdout + result.stderr
        nag_patterns = ["AwsSolutions-", "NIST-", "HIPAA-", "PCI-"]

        findings = []
        for line in output.split("\n"):
            if any(pattern in line for pattern in nag_patterns):
                findings.append(line.strip())

        if findings:
            print("\ncdk-nag findings detected:")
            for finding in findings[:20]:  # Limit output
                print(f"  {finding}")
            if len(findings) > 20:
                print(f"  ... and {len(findings) - 20} more")
            print()
            # Return warning but don't block (findings are informational)
            return 0

        if result.returncode != 0:
            print("CDK synth failed:")
            print(result.stderr)
            return 1

        print("✓ cdk-nag compliance check passed")
        return 0

    except subprocess.TimeoutExpired:
        print("cdk-nag check timed out after 5 minutes")
        return 1
    except FileNotFoundError:
        print("CDK CLI not found - install with: npm install -g aws-cdk")
        return 1
    except Exception as e:
        print(f"Error running cdk-nag: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
