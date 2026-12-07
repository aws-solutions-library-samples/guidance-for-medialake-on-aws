"""A container node that bakes in the middleware must also install its deps.

The Python node middleware is pure source and reaches its nodes two ways, and the
two ways do NOT supply the same things:

* ZIP-packaged nodes attach it as a Lambda layer AND attach shared-utilities,
  which bundles ``requests``.
* CONTAINER-packaged nodes cannot attach layers at all. Their Dockerfiles COPY
  ``node_middleware`` / ``medialake_node_core`` into ``LAMBDA_TASK_ROOT``, which
  gives them the middleware's CODE and none of its dependencies.

That gap was harmless only while the middleware reached for ``requests`` solely
when a node explicitly used ``ctx.http``. Subject resolution made the HTTP call
unconditional for any node declaring ``consumes.subject``, and 8 of the 12
subject-declaring nodes are containers — so the first real pipeline run failed at
its first node with "The 'requests' library is not installed". Unit tests could
not see it: they exercise the middleware from the repo, where ``requests`` is
simply importable.

These are static checks on the Dockerfiles because that is where the defect lives.
Nothing here builds an image.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES_DIR = _REPO_ROOT / "extensions" / "nodes"
_MIDDLEWARE_REQUIREMENTS = _REPO_ROOT / "layers" / "node-middleware-python" / "requirements.txt"

#: The COPY that means "this image bakes in the Python middleware".
_MIDDLEWARE_COPY = "layers/node-middleware-python/python/node_middleware"
#: The requirements file that must be installed alongside it.
_REQUIREMENTS_COPY = "layers/node-middleware-python/requirements.txt"

_DOCKERFILES = sorted(_NODES_DIR.glob("*/*/Dockerfile"))


def _node_name(dockerfile: Path) -> str:
    return f"{dockerfile.parent.parent.name}/{dockerfile.parent.name}"


def _middleware_dockerfiles() -> list[Path]:
    return [f for f in _DOCKERFILES if _MIDDLEWARE_COPY in f.read_text()]


def test_dockerfiles_were_found() -> None:
    """Guard against the glob silently matching nothing."""
    assert _DOCKERFILES, f"no node Dockerfiles found under {_NODES_DIR}"


def test_middleware_requirements_file_exists() -> None:
    assert _MIDDLEWARE_REQUIREMENTS.is_file(), (
        f"{_MIDDLEWARE_REQUIREMENTS} is missing. Container nodes install the "
        "middleware's runtime deps from this file; without it every image that "
        "bakes in the middleware silently ships without them."
    )


def test_middleware_requirements_pins_requests() -> None:
    """``requests`` is what the middleware's HTTP path needs and containers lack."""
    text = _MIDDLEWARE_REQUIREMENTS.read_text()
    declared = [
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert any(ln.startswith("requests") for ln in declared), (
        f"requirements.txt declares {declared} but not 'requests'. The middleware "
        "imports it lazily in HttpClient._request and raises a RuntimeError when "
        "absent, which is what every container node hit."
    )


@pytest.mark.parametrize("dockerfile", _middleware_dockerfiles(), ids=lambda p: _node_name(p))
def test_container_node_installs_middleware_requirements(dockerfile: Path) -> None:
    """Baking in the middleware obliges the image to install its deps."""
    text = dockerfile.read_text()

    assert _REQUIREMENTS_COPY in text, (
        f"{_node_name(dockerfile)} COPYs the node middleware into the image but never "
        f"installs {_REQUIREMENTS_COPY}. A container cannot attach the "
        "shared-utilities layer that supplies those deps for zip nodes, so the "
        "middleware ships with its code and none of its dependencies and any HTTP "
        "call it makes — including subject resolution — fails at runtime.\n"
        "Add, before the middleware COPY:\n"
        f"  COPY {_REQUIREMENTS_COPY} /tmp/node-middleware-requirements.txt\n"
        "  RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt"
    )

    assert re.search(
        r"^RUN\s+pip3?\s+install\s+.*node-middleware-requirements\.txt", text, re.MULTILINE
    ), (
        f"{_node_name(dockerfile)} COPYs the middleware requirements but never runs "
        "a pip install on them, so they are present in the image and not installed."
    )


@pytest.mark.parametrize("dockerfile", _middleware_dockerfiles(), ids=lambda p: _node_name(p))
def test_middleware_requirements_use_the_dockerfiles_own_pip_idiom(dockerfile: Path) -> None:
    """Install the middleware deps the same way the node installs its own.

    These images do NOT share a base. Most use the AWS Lambda Python base, where a
    bare ``pip install`` is fine. ``blend-to-glb`` uses ``debian:trixie-slim``,
    whose system Python is PEP 668 externally-managed — pip refuses outright
    without ``--break-system-packages``, which is why that Dockerfile already
    installs its own deps as ``pip3 install --break-system-packages``.

    Adding a bare ``pip install`` there failed the whole CodeBuild image pass with
    "externally-managed-environment", taking every container node's rebuild with
    it. Copying the file's existing idiom is what keeps a heterogeneous set of base
    images working.
    """
    text = dockerfile.read_text()

    own = re.search(
        r"^RUN\s+(pip3?\s+install\s+.*?)\s+-r\s+/tmp/requirements\.txt\s*$",
        text,
        re.MULTILINE,
    )
    mine = re.search(
        r"^RUN\s+(pip3?\s+install\s+.*?)\s+-r\s+/tmp/node-middleware-requirements\.txt\s*$",
        text,
        re.MULTILINE,
    )

    assert own is not None, (
        f"{_node_name(dockerfile)}: no `-r /tmp/requirements.txt` install found, so "
        "there is no established pip idiom to match. Check this Dockerfile by hand."
    )
    assert mine is not None, (
        f"{_node_name(dockerfile)}: no `-r /tmp/node-middleware-requirements.txt` install found."
    )
    assert mine.group(1) == own.group(1), (
        f"{_node_name(dockerfile)}: the middleware requirements are installed with\n"
        f"    {mine.group(1)}\n"
        f"but this image installs its own requirements with\n"
        f"    {own.group(1)}\n"
        "Use the same program and flags. This base image may reject the other form — "
        "debian:trixie-slim needs --break-system-packages (PEP 668) and fails the "
        "entire image build without it."
    )


@pytest.mark.parametrize("dockerfile", _middleware_dockerfiles(), ids=lambda p: _node_name(p))
def test_middleware_requirements_installed_before_middleware_copy(dockerfile: Path) -> None:
    """Install the deps before the code that imports them, so a layer cache miss
    on the source does not also re-run the dependency install."""
    lines = dockerfile.read_text().splitlines()
    install = next(
        (
            i
            for i, ln in enumerate(lines)
            if ln.startswith("RUN") and "node-middleware-requirements" in ln
        ),
        None,
    )
    copy = next((i for i, ln in enumerate(lines) if _MIDDLEWARE_COPY in ln), None)

    assert install is not None, f"{_node_name(dockerfile)}: no middleware-requirements install"
    assert copy is not None, f"{_node_name(dockerfile)}: no middleware COPY"
    assert install < copy, (
        f"{_node_name(dockerfile)}: the middleware requirements install (line "
        f"{install + 1}) must come BEFORE the middleware COPY (line {copy + 1}); "
        "otherwise every middleware source edit invalidates the dependency layer too."
    )
