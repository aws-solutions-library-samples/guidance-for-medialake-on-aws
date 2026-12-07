"""Worker bundles for this domain.

A package, because the invocation workers are bundled from THIS directory rather than
from each worker subdirectory: the indexer needs the projector's record mapping, and a
per-worker bundle cannot see a sibling.
"""
