"""Shared test setup for the Teams domain test suite.

The Teams Lambda handlers run with ``backend/src/teams`` as the code root,
so they use bare imports like ``from models import CreateTeamRequest`` and
``from domain.services import TeamsService``. This conftest reproduces that
layout at test time by:

  1. Adding ``backend/src`` and ``backend/src/teams`` to ``sys.path`` so bare
     names resolve;
  2. Pre-importing the submodules under the ``teams.*`` prefix and aliasing
     them as bare top-level names (``domain``, ``infra``, ``api``, ``models``),
     so both import styles point at the same module objects.

Individual test files may still register additional aliases for their own
needs (for example, mounting ``api.handler`` on the resolver); this conftest
only provides the common foundation.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Fail-fast environment variables expected by Teams route modules
os.environ.setdefault("TEAMS_TABLE_NAME", "test-teams-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_src = Path(__file__).resolve().parents[2] / "src"
_teams_src = _src / "teams"
_teams_api = _teams_src / "api"

for _p in (str(_src), str(_teams_src), str(_teams_api)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Pre-import Teams submodules via the fully-qualified package path, then
# expose them under the bare names that the Lambda handlers use.
import teams.api.models  # noqa: E402,F401
import teams.domain.events  # noqa: E402,F401
import teams.domain.models  # noqa: E402,F401
import teams.domain.validation  # noqa: E402,F401
import teams.infra.repositories  # noqa: E402,F401
import teams.infra.users_client  # noqa: E402,F401

_aliases = {
    "domain": "teams.domain",
    "domain.models": "teams.domain.models",
    "domain.events": "teams.domain.events",
    "domain.validation": "teams.domain.validation",
    "infra": "teams.infra",
    "infra.repositories": "teams.infra.repositories",
    "infra.users_client": "teams.infra.users_client",
    # The Teams handlers import the request models via bare ``from models``
    # because they live at ``backend/src/teams/api/models.py`` and the
    # Lambda code root for ``api/`` is ``backend/src/teams/api``.
    "models": "teams.api.models",
}

for _alias, _target in _aliases.items():
    sys.modules.setdefault(_alias, sys.modules[_target])

# Import services last so its ``from models import ...`` / ``from domain ...``
# bare imports find the aliases we just registered.
import teams.domain.services  # noqa: E402,F401

sys.modules.setdefault("domain.services", sys.modules["teams.domain.services"])
