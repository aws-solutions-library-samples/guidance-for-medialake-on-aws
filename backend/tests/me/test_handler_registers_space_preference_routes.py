"""The Me Lambda's handler registers the four Space preference routes by itself.

The other tests import ``routes.space_preferences`` directly, which registers the routes
whatever ``handler.py`` does. A merge that dropped the module from the handler's import list
would leave the routes out of the deployed Lambda and no such test would notice. This one
imports the handler alone, in a fresh interpreter, and reads its route table.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
_ROOT = _BACKEND.parent

_PROGRAM = """
import json, handler
app = handler.app
routes = list(app._static_routes) + list(app._dynamic_routes)
print(json.dumps(sorted({(r.method, r.path) for r in routes})))
"""

_EXPECTED = {
    ("GET", "/me/spaces/<space_id>/prefs"),
    ("GET", "/me/spaces/<space_id>/prefs/<key>"),
    ("PUT", "/me/spaces/<space_id>/prefs/<key>"),
    ("DELETE", "/me/spaces/<space_id>/prefs/<key>"),
}


def _routes_of_a_fresh_handler() -> set[tuple[str, str]]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            [
                str(_BACKEND / "src" / "me" / "api"),
                str(_BACKEND / "src" / "me"),
                str(_ROOT / "layers" / "shared-utilities" / "python"),
            ]
        ),
        "AWS_DEFAULT_REGION": "us-east-1",
        "ME_TABLE_NAME": "unused",
    }
    out = subprocess.run(
        [sys.executable, "-c", _PROGRAM], env=env, capture_output=True, text=True, check=True
    )
    return {tuple(r) for r in json.loads(out.stdout.strip().splitlines()[-1])}


def test_the_handler_alone_serves_the_four_space_preference_routes():
    assert _routes_of_a_fresh_handler() >= _EXPECTED


def test_the_older_routes_are_still_there_so_the_check_reads_the_right_table():
    routes = _routes_of_a_fresh_handler()
    assert ("GET", "/me/favorites") in routes
    assert ("GET", "/me/saved-searches") in routes
