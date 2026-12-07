"""
Notification Lambda Tests

Test modules for notification system Lambda functions.
"""

# Runtime path guard: when pytest imports this package it has already
# inserted ``backend/src`` onto sys.path (so ``notifications.*``
# resolves). That makes the sibling ``backend/src/config`` package
# available, which shadows this domain's local ``config.py`` module.
# Re-promote the notifications root so the Lambda-style bare imports
# (``from config import Config``) inside the domain code resolve against
# ``backend/src/notifications/config.py`` rather than the other domain.
import sys
from pathlib import Path as _Path

_domain_root = str(_Path(__file__).resolve().parents[1])
if _domain_root in sys.path:
    sys.path.remove(_domain_root)
sys.path.insert(0, _domain_root)
