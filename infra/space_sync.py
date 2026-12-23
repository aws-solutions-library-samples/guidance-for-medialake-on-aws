"""Run the Space sync step inside the CDK app.

``frontend/scripts/sync-spaces.mjs`` copies ``extensions/spaces/<id>/<version>/`` into the
generated, git-ignored ``frontend/src/spaces/`` folder. The UI build receives only the
``frontend/`` folder, so the copy has to exist when the folder is packaged and hashed; that is
at synth, just before the UI source asset is created. Every deploy path ends in ``cdk synth``
(``make deploy`` is a bare ``cdk deploy``, and the pipelines call ``cdk synth`` directly), so
running it here covers all of them.

The script exits 0 and leaves the copy alone when there is no ``extensions/`` folder beside the
UI folder, and exits 1 on a bad manifest, which fails the synth.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path("scripts") / "sync-spaces.mjs"

#: Environment variable the sync script reads; the deploy configuration sets it through the
#: CDK context key ``spaces_exclude_examples``.
EXCLUDE_EXAMPLES_ENV = "MEDIALAKE_SPACES_EXCLUDE_EXAMPLES"


_FALSE = ("0", "false", "no")


def spaces_exclude_examples(context_value: object, setting: bool | None) -> bool:
    """Whether the build leaves the example Spaces out.

    ``context_value`` is the CDK context key ``spaces_exclude_examples`` (``-c`` on the command
    line), which wins when given. ``setting`` is ``deployment.spaces_exclude_examples`` from the
    merged configuration. A missing or unreadable value leaves examples out: the safe side.
    """
    if context_value is not None:
        text = str(context_value).strip().lower()
        return text not in _FALSE  # "true" and anything unreadable both leave examples out
    return True if setting is None else setting


def sync_spaces(ui_source_path: str, *, exclude_examples: bool = False) -> bool:
    """Sync the Spaces into ``ui_source_path``. Returns True when the script ran.

    A UI folder without the script (a test fixture, a custom source) has no Spaces to sync
    and is left alone. A script that fails raises, so a Space that fails validation fails the
    synth and with it the deploy.
    """
    script = Path(ui_source_path) / SCRIPT
    if not script.is_file():
        return False
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("node is required to sync the Spaces before the UI asset is created")
    # Whole environment on purpose: a narrow one can break node on some hosts; no secret is read.
    env = {**os.environ, EXCLUDE_EXAMPLES_ENV: "1" if exclude_examples else "0"}
    result = subprocess.run(  # noqa: S603 — fixed argv: node and the repository's own script
        [node, str(script)],
        cwd=ui_source_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Space sync failed (exit {result.returncode}):\n{result.stderr or result.stdout}"
        )
    return True
