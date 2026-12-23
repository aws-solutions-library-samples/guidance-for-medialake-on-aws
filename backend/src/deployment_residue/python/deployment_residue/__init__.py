"""Detect and remove what a previous deployment of one prefix+env left behind.

Pure boto3/stdlib so it loads in any Lambda. Entry points: ``sweep`` and ``scan``
(runner), ``Scope`` (scope), ``format_blocked`` (result).
"""

from .result import Result, format_blocked
from .runner import PHASES, scan, sweep
from .scope import Scope

__all__ = ["PHASES", "Result", "Scope", "format_blocked", "scan", "sweep"]
