"""tams 1.0.0 worker package root (regular package for deterministic test import).

In Lambda this directory is the deployed code root and modules import each other by
bare name (``from observe import ...``); the shared-utilities layer supplies
``shared_utilities``. For tests, ``conftest.py`` puts this directory, its parent and the
repository's shared-utilities source on ``sys.path``.
"""
