"""Shell guards shared by the inline CodeBuild buildspecs.

CodeBuild runs ``post_build`` even when ``build`` failed (probed in a dev account,
2026-11-10: ``BUILD:FAILED`` then ``POST_BUILD:SUCCEEDED``). A buildspec whose
``post_build`` publishes (a layer version, an SSM pointer, an S3 artifact, a catalog
row) must start it with :data:`REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD`. The YAML
buildspecs under ``layers/buildspecs/`` carry the same statement.
"""

REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD = (
    'if [ "$CODEBUILD_BUILD_SUCCEEDING" != "1" ]; then '
    'echo "ERROR: the build phase failed; not publishing"; exit 1; fi'
)


def pip_install_with_retries(target: str, requirements: str) -> str:
    """One shell command: ``pip install`` retried three times, exiting 1 if it never succeeds.

    A multi-line command is one script whose LAST statement's status is all CodeBuild
    sees, so an install is never followed by anything that could mask its failure.
    """
    return (
        f'if [ -s "{requirements}" ] && grep -qv "^#" "{requirements}"; then '
        "installed=0; "
        "for attempt in 1 2 3; do "
        f'if pip install --target "{target}" -r "{requirements}" '
        "--quiet --no-cache-dir --retries 5 --timeout 60; then installed=1; break; fi; "
        'echo "pip install failed (attempt $attempt of 3); retrying in $((attempt * 15))s"; '
        "sleep $((attempt * 15)); "
        "done; "
        'if [ "$installed" != "1" ]; then '
        'echo "ERROR: pip install failed after 3 attempts; refusing to build a layer '
        'without its dependencies"; exit 1; fi; '
        'else echo "No pip dependencies to install"; fi'
    )


def verify_requirements_installed(target: str, requirements: str) -> str:
    """One shell command: every distribution named in ``requirements`` has a dist-info.

    Run before anything strips ``*.dist-info``. Names are normalised PEP 503 style on
    both sides (lower case, ``_`` and ``.`` as ``-``).
    """
    return (
        f'if [ -s "{requirements}" ]; then '
        f"ls \"{target}\" 2>/dev/null | grep -E '\\.dist-info$' "
        "| sed -E 's/-[^-]+\\.dist-info$//' | tr 'A-Z_.' 'a-z--' | sort -u > /tmp/installed-dists.txt; "
        "missing=0; "
        f"for dist in $(grep -E '^[A-Za-z0-9]' \"{requirements}\" "
        "| sed -E 's/[][<>=!~ ;\\\\].*$//' | tr 'A-Z_.' 'a-z--' | sort -u); do "
        'if ! grep -qx "$dist" /tmp/installed-dists.txt; then echo "MISSING: $dist"; missing=1; fi; '
        "done; "
        'if [ "$missing" = "1" ]; then '
        'echo "ERROR: the layer is missing dependencies listed in its requirements"; exit 1; fi; '
        'echo "All requirements present"; fi'
    )
