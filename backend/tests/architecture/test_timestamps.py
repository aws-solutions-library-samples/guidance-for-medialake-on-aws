"""Architecture test: no int timestamp fields in response models.

The platform SHALL NOT expose integer epoch timestamps in any API response model.
"""

import ast
from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parent.parent.parent / "src"

# Field name substrings that indicate a timestamp
TIMESTAMP_INDICATORS = {"time", "_at", "timestamp"}

# Fields that are legitimately int (e.g., DynamoDB TTL epoch values)
#
# NOTE the rule this test enforces is about *epoch timestamps*, but it detects them by
# substring — so a field whose name merely contains "time" is caught even when it is a
# duration or an offset. A duration must stay numeric: the frontend sorts and sums on
# screen time, and a string would make both wrong. Exemptions below are all of that kind.
ALLOWED_INT_FIELDS: set[tuple[str, str]] = {
    ("AuditRecordResponse", "expires_at"),  # DynamoDB TTL — not a user-facing timestamp
    # PersonaIdentity: offsets and durations in milliseconds, not instants.
    ("FaceResponse", "frame_time_ms"),  # offset into the source asset
    ("IdentityRollupResponse", "total_screen_time_ms"),  # summed duration
    ("AssetPersonResponse", "screen_time_ms"),  # summed duration
    # A DURATION, not a timestamp — the "time" substring heuristic
    # false-positives on *_timeout_* names.
    ("NodeVersionResponse", "default_timeout_seconds"),
}


def _find_api_model_files() -> list[Path]:
    """Find all */api/models.py files under backend/src/."""
    return sorted(BACKEND_SRC.glob("*/api/models.py"))


def _extract_response_model_fields(filepath: Path) -> list[tuple[str, str, str, int]]:
    """Extract (class_name, field_name, annotation, lineno) from *Response classes.

    Only returns fields whose annotation is 'int' and whose name contains
    a timestamp indicator.
    """
    source = filepath.read_text()
    tree = ast.parse(source, filename=str(filepath))
    results: list[tuple[str, str, str, int]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        if not node.name.endswith("Response"):
            continue

        for item in node.body:
            if not isinstance(item, ast.AnnAssign):
                continue
            if not isinstance(item.target, ast.Name):
                continue

            field_name = item.target.id
            annotation_str = _annotation_to_str(item.annotation)

            # Check if this looks like a timestamp field with int type
            is_timestamp = any(ind in field_name.lower() for ind in TIMESTAMP_INDICATORS)
            is_int = annotation_str in ("int", "int | None", "Optional[int]")

            if is_timestamp and is_int and (node.name, field_name) not in ALLOWED_INT_FIELDS:
                results.append((node.name, field_name, annotation_str, item.lineno))

    return results


def _annotation_to_str(node: ast.AST) -> str:
    """Convert an annotation AST node to a readable string."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _annotation_to_str(node.left)
        right = _annotation_to_str(node.right)
        return f"{left} | {right}"
    if isinstance(node, ast.Subscript):
        value = _annotation_to_str(node.value)
        slice_str = _annotation_to_str(node.slice)
        return f"{value}[{slice_str}]"
    if isinstance(node, ast.Attribute):
        return f"{_annotation_to_str(node.value)}.{node.attr}"
    return ast.dump(node)


def test_all_timestamps_are_strings():
    """Verify no *Response model has int-typed timestamp fields."""
    model_files = _find_api_model_files()
    assert model_files, "No api/models.py files found — check BACKEND_SRC path"

    violations: list[str] = []
    for filepath in model_files:
        domain = filepath.parent.parent.name
        fields = _extract_response_model_fields(filepath)
        for class_name, field_name, annotation, lineno in fields:
            violations.append(
                f"{domain}/api/models.py:{lineno} — "
                f"{class_name}.{field_name}: {annotation} (should be str)"
            )

    assert not violations, (
        f"{len(violations)} int timestamp field(s) found in Response models:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )
