"""Meta package for the Media Lake Lambda layers workspace.

This package is intentionally empty. It exists so the workspace root
(``media-lake-layers``) is a buildable project for hatchling/uv/pip
(editable and wheel builds), letting ``uv sync`` / ``uv export`` /
``uv pip sync`` treat the workspace root like any normal package.

It is never deployed to Lambda and must not re-export layer code —
layers are imported under their own names (``shared_utilities``,
``opensearch_client``, ...) exactly as they resolve at Lambda runtime.
"""

__version__ = "1.0.0"
