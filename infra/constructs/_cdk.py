"""Re-export Construct and other classes from the real pip 'constructs' package.

Individual construct modules use 'from ._cdk import Construct' to get the
real Construct class without triggering the package shadowing issue.
"""

import sys as _sys

# The real constructs module is loaded by __init__.py and cached here
_real = _sys.modules.get("constructs._real_pip_constructs")
if _real is None:
    raise ImportError(
        "Real 'constructs' pip package not loaded. Ensure constructs/__init__.py has run first."
    )

Construct = _real.Construct
IConstruct = _real.IConstruct
Node = _real.Node
Dependable = _real.Dependable
DependencyGroup = _real.DependencyGroup
IDependable = _real.IDependable
