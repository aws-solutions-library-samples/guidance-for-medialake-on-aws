"""Layer validation utilities.

This module provides functions to validate layer directory structures
and pyproject.toml configurations.
"""

from pathlib import Path

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[import-not-found]


def validate_layer_directory(layer_path: str | Path) -> bool:
    """Validate that a layer directory has required structure.

    A valid layer directory must contain:
    - pyproject.toml with name, version, and dependencies fields

    Args:
        layer_path: Path to the layer directory

    Returns:
        True if the layer directory is valid, False otherwise

    **Layer Validation**
    """
    layer_path = Path(layer_path)

    # Check pyproject.toml exists
    pyproject_path = layer_path / "pyproject.toml"
    if not pyproject_path.exists():
        return False

    # Parse and validate pyproject.toml
    try:
        with open(pyproject_path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return False

    # Check required fields
    project = data.get("project", {})
    if not project.get("name"):
        return False
    if not project.get("version"):
        return False
    if "dependencies" not in project:
        return False

    return True


def discover_workspace_members(workspace_root: str | Path) -> list[str]:
    """Discover all workspace members (layer directories) in a workspace.

    Scans subdirectories of the workspace root for directories containing
    pyproject.toml files.

    Args:
        workspace_root: Path to the workspace root directory

    Returns:
        List of layer directory names that contain pyproject.toml files

    **Workspace Member Discovery**
    """
    workspace_root = Path(workspace_root)
    members = []

    if not workspace_root.exists():
        return members

    for item in workspace_root.iterdir():
        if item.is_dir() and not item.name.startswith("."):
            pyproject_path = item / "pyproject.toml"
            if pyproject_path.exists():
                members.append(item.name)

    return sorted(members)


def validate_layer_source_structure(layer_path: str | Path) -> bool:
    """Validate that a layer has correct source directory structure.

    A valid layer source structure must have:
    - src/{layer_name_snake_case}/__init__.py

    Args:
        layer_path: Path to the layer directory

    Returns:
        True if the source structure is valid, False otherwise

    **Layer Source Directory Structure**
    """
    layer_path = Path(layer_path)

    # Get layer name from pyproject.toml
    pyproject_path = layer_path / "pyproject.toml"
    if not pyproject_path.exists():
        return False

    try:
        with open(pyproject_path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return False

    layer_name = data.get("project", {}).get("name", "")
    if not layer_name:
        return False

    # Convert layer name to snake_case (replace hyphens with underscores)
    snake_case_name = layer_name.replace("-", "_")

    # Check src/{snake_case_name}/__init__.py exists
    init_path = layer_path / "src" / snake_case_name / "__init__.py"
    return init_path.exists()


def validate_layer_test_structure(layer_path: str | Path) -> bool:
    """Validate that a layer has correct test directory structure.

    A valid layer test structure must have:
    - tests/ directory

    Args:
        layer_path: Path to the layer directory

    Returns:
        True if the test structure is valid, False otherwise

    **Layer Test Directory Structure**
    """
    layer_path = Path(layer_path)
    tests_dir = layer_path / "tests"
    return tests_dir.exists() and tests_dir.is_dir()
