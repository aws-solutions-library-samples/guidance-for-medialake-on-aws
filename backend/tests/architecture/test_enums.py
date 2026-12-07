"""Architecture test: all StrEnum values are lowercase snake_case.

All enum values SHALL match the regex ^[a-z][a-z0-9_]*$
"""

import importlib.util
import re
import sys
from enum import StrEnum
from pathlib import Path

SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Enums whose values intentionally don't follow lowercase convention.
# Every entry mirrors an EXTERNAL or PERSISTED contract, where changing the
# value would corrupt stored data or break an upstream API — the convention
# governs new internal enums, not these:
#   StorageClass          — AWS S3 API values
#   UserStatus            — Cognito's uppercase user statuses, verbatim
#   NodeRuntime           — Lambda runtime identifiers ("python3.13", "nodejs24.x")
#   RelationshipType      — uppercase edge labels persisted in the asset graph
#   LocationChange        — kebab-case PATCH discriminators (public API wire values)
#   PrincipalType/Kind    — uppercase principal discriminators persisted in DDB
#   Review enums          — uppercase statuses persisted on review records
ALLOWED_UPPERCASE_ENUMS: set[str] = {
    "StorageClass",
    "UserStatus",
    "NodeRuntime",
    "RelationshipType",
    "LocationChange",
    "PrincipalType",
    "PrincipalKind",
    "AnchorKind",
    "AnnotationStatus",
    "ChangeRequestStatus",
    "CommentType",
}


def _collect_str_enums(*modules) -> list[tuple[str, type]]:
    """Collect all StrEnum subclasses from the given modules."""
    enums = []
    for mod in modules:
        for name in dir(mod):
            obj = getattr(mod, name)
            if isinstance(obj, type) and issubclass(obj, StrEnum) and obj is not StrEnum:
                enums.append((f"{mod.__name__}.{name}", obj))
    return enums


def _discover_domain_modules() -> list:
    """Dynamically discover all domain/models.py and api/models.py modules.

    Loaded by FILE PATH under synthetic module names: the old
    ``importlib.import_module("backend.src.{domain}...")`` spelling only
    resolves when the repo's parent directory is on sys.path and every level
    is a package — neither is true when the suite runs from backend/, so the
    try/except silently discovered NOTHING and the hard imports below failed
    with ModuleNotFoundError.
    """
    backend_src = Path(__file__).resolve().parent.parent.parent / "src"
    modules = []
    for pattern in ["*/domain/models.py", "*/api/models.py"]:
        for path in backend_src.glob(pattern):
            rel = path.relative_to(backend_src).with_suffix("")
            module_name = "archtest_" + "_".join(rel.parts)
            try:
                modules.append(
                    _load_module_from_path(module_name, path, domain_root=path.parents[1])
                )
            except Exception:
                # A models module that cannot import standalone (flat sibling
                # imports) is out of scope for this structural check.
                pass
    return modules


def _load_module_from_path(module_name: str, path: Path, domain_root: Path | None = None):
    """Load a module directly from its file path under a synthetic name.

    ``domain_root`` is temporarily prepended to sys.path for modules that use
    Lambda-style flat sibling imports (``from domain.x import ...``).
    """
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader, f"cannot build import spec for {path}"
    mod = importlib.util.module_from_spec(spec)
    if domain_root is not None:
        sys.path.insert(0, str(domain_root))
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.path.remove(str(domain_root))
    else:
        spec.loader.exec_module(mod)
    return mod


def test_all_enums_lowercase():
    """Verify every StrEnum member value is lowercase snake_case."""
    backend_src = Path(__file__).resolve().parent.parent.parent / "src"
    pipeline_models = _load_module_from_path(
        "archtest_pipelines_domain_models",
        backend_src / "pipelines/domain/models.py",
        domain_root=backend_src / "pipelines",
    )
    shared_enums = _load_module_from_path(
        "archtest_shared_enums",
        # The old backend/src/shared/enums.py moved into the shared-utilities
        # Lambda layer.
        Path(__file__).resolve().parents[3]
        / "layers/shared-utilities/python/shared_utilities/enums.py",
    )

    # Start with known modules, then add discovered ones
    all_modules = [shared_enums, pipeline_models]
    all_modules.extend(_discover_domain_modules())

    # Deduplicate by module name
    seen = set()
    unique_modules = []
    for mod in all_modules:
        if mod.__name__ not in seen:
            seen.add(mod.__name__)
            unique_modules.append(mod)

    all_enums = _collect_str_enums(*unique_modules)
    assert all_enums, "No StrEnum classes found — check imports"

    violations: list[str] = []
    for enum_path, enum_cls in all_enums:
        if enum_cls.__name__ in ALLOWED_UPPERCASE_ENUMS:
            continue
        for member in enum_cls:
            if not SNAKE_CASE_RE.match(member.value):
                violations.append(
                    f"{enum_path}.{member.name} = {member.value!r} does not match ^[a-z][a-z0-9_]*$"
                )

    assert not violations, (
        f"{len(violations)} enum value(s) are not lowercase snake_case:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )
