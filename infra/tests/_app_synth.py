"""The environment a test hands to an ``app.py`` synth subprocess.

Several test modules set ``CDK_DEFAULT_ACCOUNT`` in ``os.environ`` at import time so
their in-process stacks have an account. That value is process-wide, so a full-app
synth that inherits ``os.environ`` sees it as the caller's account. When the local
``deploy-config.yaml`` binds an environment to a real account,
``config.deploy_selection.resolve_environment_account`` then skips that environment
as "credentials for another account", and ``app.py`` exits 0 having synthesized no
stacks — every assertion downstream fails with "no such stack". Whether it happens
depends only on which modules xdist collected into the same worker first.

A test synth is an offline synth: no caller account, so a bound environment resolves
to its bound account and an unbound one to ``MEDIALAKE_SYNTH_ACCOUNT``.

CI has no ``deploy-config.yaml`` binding, so every environment there is unbound. Without
the leaked caller account an unbound environment needs ``MEDIALAKE_SYNTH_ACCOUNT`` or
bucket naming refuses to proceed ("account_id unresolved"), so a placeholder is supplied
when the caller has not set one.
"""

from __future__ import annotations

import os

#: Caller identity a test module may have leaked into ``os.environ``.
_CALLER_ACCOUNT_KEYS = ("CDK_DEFAULT_ACCOUNT",)

#: Naming-only placeholder for an unbound environment, as the CI synth job uses.
_PLACEHOLDER_SYNTH_ACCOUNT = "111122223333"


def inherited_env() -> dict[str, str]:
    """``os.environ`` without the caller account, for an ``app.py`` subprocess."""
    env = {k: v for k, v in os.environ.items() if k not in _CALLER_ACCOUNT_KEYS}
    env.setdefault("MEDIALAKE_SYNTH_ACCOUNT", _PLACEHOLDER_SYNTH_ACCOUNT)
    return env
