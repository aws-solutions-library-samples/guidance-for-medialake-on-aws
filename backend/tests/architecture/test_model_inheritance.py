"""Architecture tests for model inheritance conventions.

    THE architecture test SHALL verify that no *Request or *Response model
    directly inherits from raw BaseModel.

Scans all backend/src/*/api/models.py files using AST parsing to ensure:
- All *Request models inherit from BaseRequest (not raw BaseModel)
- All *Response models inherit from BaseResponse (not raw BaseModel)
"""

import ast
from pathlib import Path

# Exceptions: classes that intentionally don't follow the pattern
# (e.g., value objects, error detail models, or legacy wrappers)
ALLOWED_EXCEPTIONS: set[str] = set()

BACKEND_SRC = Path(__file__).resolve().parent.parent.parent / "src"


def _find_api_model_files() -> list[Path]:
    """Find all */api/models.py and */api/routes/*.py files under backend/src/."""
    files: list[Path] = []
    files.extend(BACKEND_SRC.glob("*/api/models.py"))
    files.extend(BACKEND_SRC.glob("*/api/routes/*.py"))
    return sorted(set(files))


def _extract_classes_with_bases(filepath: Path) -> list[tuple[str, list[str]]]:
    """Parse a Python file and return (class_name, [base_class_names]) tuples."""
    source = filepath.read_text()
    tree = ast.parse(source, filename=str(filepath))
    results = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            base_names = []
            for base in node.bases:
                if isinstance(base, ast.Name):
                    base_names.append(base.id)
                elif isinstance(base, ast.Attribute):
                    base_names.append(base.attr)
            results.append((node.name, base_names))
    return results


def test_request_models_inherit_base_request():
    """Verify no *Request model directly inherits BaseModel.

    All request models (classes ending in 'Request') in api/models.py files
    must inherit from BaseRequest, not raw pydantic.BaseModel.
    """
    model_files = _find_api_model_files()
    assert model_files, "No api/models.py files found — check BACKEND_SRC path"

    violations: list[str] = []

    for filepath in model_files:
        domain = filepath.parent.parent.name
        classes = _extract_classes_with_bases(filepath)

        for class_name, bases in classes:
            if not class_name.endswith("Request"):
                continue
            if class_name in ALLOWED_EXCEPTIONS:
                continue
            if "BaseModel" in bases:
                violations.append(
                    f"{domain}/api/models.py::{class_name} inherits BaseModel "
                    f"(should inherit BaseRequest)"
                )

    assert not violations, (
        f"{len(violations)} Request model(s) inherit raw BaseModel instead of BaseRequest:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )


def test_response_models_inherit_base_response():
    """Verify no *Response model directly inherits BaseModel.

    All response models (classes ending in 'Response') in api/models.py files
    must inherit from BaseResponse, not raw pydantic.BaseModel.
    """
    model_files = _find_api_model_files()
    assert model_files, "No api/models.py files found — check BACKEND_SRC path"

    violations: list[str] = []

    for filepath in model_files:
        domain = filepath.parent.parent.name
        classes = _extract_classes_with_bases(filepath)

        for class_name, bases in classes:
            if not class_name.endswith("Response"):
                continue
            if class_name in ALLOWED_EXCEPTIONS:
                continue
            if "BaseModel" in bases:
                violations.append(
                    f"{domain}/api/models.py::{class_name} inherits BaseModel "
                    f"(should inherit BaseResponse)"
                )

    assert not violations, (
        f"{len(violations)} Response model(s) inherit raw BaseModel instead of BaseResponse:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )
