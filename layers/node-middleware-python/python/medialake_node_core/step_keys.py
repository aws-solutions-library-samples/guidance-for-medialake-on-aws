"""One way to build the idempotency key of a node's service call.

The key is ``prefix`` plus the SHA-256 of the JSON encoding of its parts. JSON, not a joined
string: a separator inside an id (``a|b``) cannot make two different part lists read the same.
Put the run (execution id), the step (instance id) and the Map iteration among the parts so a
retry of one iteration repeats the key and a different iteration does not.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

__all__ = ["step_key"]


def step_key(prefix: str, parts: Sequence[str], length: int | None = None) -> str:
    """``prefix`` + the hex digest of ``parts`` (cut to ``length`` hex characters if given)."""
    digest = hashlib.sha256(json.dumps(list(parts)).encode()).hexdigest()
    return prefix + (digest[:length] if length else digest)
