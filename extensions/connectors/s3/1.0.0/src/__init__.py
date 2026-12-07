"""s3 connector worker package root (regular package for deterministic test import).

In Lambda this directory is the deployed code root and modules import each other
by bare name (``from classifier import ...``). For tests, ``conftest.py`` puts
this directory and its parent on ``sys.path`` so ``src.handler`` and the bare
imports both resolve; this ``__init__`` makes ``src`` a regular package so it
wins over the monorepo ``backend/src`` namespace package.
"""
