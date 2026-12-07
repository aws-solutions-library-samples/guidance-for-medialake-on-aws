"""Conftest for connectors API tests.

The connectors API modules use Lambda-runtime bare imports (``from models import
...`` and ``from domain import keys``) that assume ``backend/src/connectors`` and
``backend/src/connectors/api`` are the code roots. To import the repository in
tests we must briefly make those bare names resolve to the connectors package.

Other domains (e.g. ``assets``, ``nodes``) also use the bare names ``domain`` and
``models`` for *their* packages, and pytest shares one interpreter for the whole
session. To avoid breaking those domains when the suite is run together, we
activate the connectors layout only long enough to import the module under test
(which captures its references at import time) and then restore the previous
``sys.path`` / ``sys.modules`` state.
"""

import sys
from pathlib import Path

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

# --- snapshot global state we are about to mutate -------------------------------
_saved_path = list(sys.path)
_BARE_NAMES = ("models", "domain", "domain.keys")
_saved_modules = {name: sys.modules.get(name) for name in _BARE_NAMES}

# --- activate the connectors Lambda layout --------------------------------------
# connectors/api first (so ``from models import ...`` -> connectors/api/models.py),
# then connectors (so ``from domain import keys`` -> connectors/domain/keys.py).
for _p in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.keys as _c_keys  # noqa: E402

sys.modules["models"] = _c_models
sys.modules["domain"] = _c_domain
sys.modules["domain.keys"] = _c_keys
_c_domain.keys = _c_keys

# Import the module under test now, while the bare names resolve to connectors.
# It captures its own references (``VersionCatalogEntry``, ``domain.keys``) at
# import time, so the bindings survive the restore below.
import connectors.api.repository  # noqa: E402,F401

# --- restore global state so other domains' bare imports are unaffected ---------
for _name, _module in _saved_modules.items():
    if _module is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _module
sys.path[:] = _saved_path
