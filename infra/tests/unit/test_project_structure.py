"""Property-based tests for project structure correctness.

These tests verify that the project restructuring maintains correctness properties.
"""

import os


class TestImportPathCorrectness:
    """Property tests for import path correctness after restructuring."""

    def test_uses_cdk_stacks_imports(self):
        """
        **Consistent stacks imports**

        For any Python file in the infra/ directory that imports stacks,
        it should use stacks (not cdk_stacks).
        """
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))

        violations = []
        for root, _, files in os.walk(infrastructure_dir):
            # Skip __pycache__ directories and test files
            if "__pycache__" in root or "test_" in root:
                continue
            for file in files:
                if file.endswith(".py") and not file.startswith("test_"):
                    filepath = os.path.join(root, file)
                    with open(filepath, encoding="utf-8") as f:
                        content = f.read()

                    # Check for old 'cdk_stacks' imports
                    if "from cdk_stacks" in content or "import cdk_stacks" in content:
                        violations.append(filepath)

        assert not violations, (
            f"Files with old cdk_stacks imports (should use stacks): {violations}"
        )

    def test_uses_cdk_constructs_imports(self):
        """
        **Consistent constructs imports**

        For any Python file in the infra/ directory that imports constructs,
        it should use constructs for local constructs (CDK's constructs package is fine).
        """
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))

        violations = []
        for root, _, files in os.walk(infrastructure_dir):
            # Skip __pycache__ directories and test files
            if "__pycache__" in root or "test_" in root:
                continue
            for file in files:
                if file.endswith(".py") and not file.startswith("test_"):
                    filepath = os.path.join(root, file)
                    with open(filepath, encoding="utf-8") as f:
                        content = f.read()

                    # Check for old cdk_constructs or other old names
                    if (
                        "cdk_constructs" in content
                        or "ml_constructs" in content
                        or "media_lake_constructs" in content
                    ):
                        violations.append(filepath)

        assert not violations, (
            f"Files with old construct imports (should use constructs): {violations}"
        )


class TestDirectoryStructure:
    """Unit tests for directory structure after restructuring."""

    def test_infrastructure_directory_exists(self):
        """Verify infra/ directory exists with required files."""
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))

        assert os.path.isdir(infrastructure_dir)
        assert os.path.isfile(os.path.join(infrastructure_dir, "app.py"))
        assert os.path.isfile(os.path.join(infrastructure_dir, "pyproject.toml"))
        # constants is a package (split from the former monolithic constants.py)
        constants_pkg = os.path.join(infrastructure_dir, "constants")
        assert os.path.isdir(constants_pkg)
        assert os.path.isfile(os.path.join(constants_pkg, "__init__.py"))

    def test_cdk_stacks_directory_exists(self):
        """Verify stacks/ directory exists with stack files."""
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        stacks_dir = os.path.join(infrastructure_dir, "stacks")

        assert os.path.isdir(stacks_dir)
        assert os.path.isfile(os.path.join(stacks_dir, "__init__.py"))
        assert os.path.isfile(os.path.join(stacks_dir, "auth_stack.py"))
        assert os.path.isfile(os.path.join(stacks_dir, "user_interface_stack.py"))

    def test_cdk_constructs_directory_exists(self):
        """Verify constructs/ directory exists with construct files."""
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        constructs_dir = os.path.join(infrastructure_dir, "constructs")

        assert os.path.isdir(constructs_dir)
        assert os.path.isfile(os.path.join(constructs_dir, "__init__.py"))

    def test_lambdas_directory_exists(self):
        """Verify backend/src/ directory exists."""
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        backend_src_dir = os.path.join(os.path.dirname(infrastructure_dir), "backend", "src")

        assert os.path.isdir(backend_src_dir)

    def test_tests_directory_structure(self):
        """Verify tests/ directory has proper structure."""
        tests_dir = os.path.dirname(os.path.dirname(__file__))

        assert os.path.isdir(os.path.join(tests_dir, "unit"))
        assert os.path.isdir(os.path.join(tests_dir, "integration"))
        assert os.path.isfile(os.path.join(tests_dir, "conftest.py"))


class TestFrontendPath:
    """Property tests for frontend path references."""

    def test_no_user_interface_references(self):
        """
        **No references to old frontend path**

        For any configuration file, no reference should use user_interface/ -
        all should use frontend/ instead.
        """
        project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
        old_path = "user" + "_interface"  # Split to avoid self-detection

        config_files = [
            os.path.join(project_root, "cdk.json"),
            os.path.join(project_root, "infra", "pyproject.toml"),
        ]

        violations = []
        for filepath in config_files:
            if os.path.exists(filepath):
                with open(filepath, encoding="utf-8") as f:
                    content = f.read()

                if old_path in content:
                    violations.append(filepath)

        assert not violations, f"Files with old user_interface references: {violations}"

    def test_frontend_directory_exists(self):
        """Verify frontend/ directory exists (renamed from user_interface/)."""
        project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

        assert os.path.isdir(os.path.join(project_root, "frontend"))
        assert os.path.isfile(os.path.join(project_root, "frontend", "package.json"))
        assert not os.path.exists(os.path.join(project_root, "user_interface"))


class TestLambdaStructure:
    """Property tests for Lambda structure correctness."""

    def test_lambda_functions_have_requirements(self):
        """
        All Lambda functions have requirements.txt**

        For any Lambda function directory in backend/src/ (excluding shared/ and layers/),
        there should be a requirements.txt file present.
        """
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        lambdas_dir = os.path.join(os.path.dirname(infrastructure_dir), "backend", "src")

        # Directories to exclude from the check
        excluded_dirs = {"shared", "layers", "api", "build_and_deploy", "__pycache__", "workers"}

        violations = []

        def check_lambda_dir(path: str) -> None:
            """Recursively check for Lambda directories with handler.py."""
            if not os.path.isdir(path):
                return
            for item in os.listdir(path):
                item_path = os.path.join(path, item)
                if os.path.isdir(item_path) and item not in excluded_dirs:
                    # Check if this is a Lambda directory (has handler.py or index.py)
                    has_handler = os.path.isfile(
                        os.path.join(item_path, "handler.py")
                    ) or os.path.isfile(os.path.join(item_path, "index.py"))
                    if has_handler:
                        requirements_path = os.path.join(item_path, "requirements.txt")
                        if not os.path.isfile(requirements_path):
                            violations.append(item_path)
                    else:
                        # Recurse into subdirectories
                        check_lambda_dir(item_path)

        check_lambda_dir(lambdas_dir)

        assert not violations, f"Lambda directories missing requirements.txt: {violations}"

    def test_lambda_naming_consistency(self):
        """
        **Lambda directory naming consistency**

        For any Lambda function directory in backend/src/,
        the directory name should not end with _lambda suffix.
        """
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        lambdas_dir = os.path.join(os.path.dirname(infrastructure_dir), "backend", "src")

        violations = []

        if os.path.isdir(lambdas_dir):
            for root, dirs, _ in os.walk(lambdas_dir):
                for dir_name in dirs:
                    if dir_name.endswith("_lambda"):
                        violations.append(os.path.join(root, dir_name))

        assert not violations, f"Lambda directories with _lambda suffix: {violations}"

    def test_lambda_handlers_have_tests(self):
        """
        **All Lambda handlers have tests**

        For any Lambda function with a handler.py file, there should be a
        corresponding test file in a tests/ subdirectory.
        """
        infrastructure_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        lambdas_dir = os.path.join(os.path.dirname(infrastructure_dir), "backend", "src")

        # Directories to exclude from the check
        excluded_dirs = {"shared", "layers", "api", "build_and_deploy", "__pycache__", "workers"}

        violations = []

        def check_lambda_dir(path: str) -> None:
            """Recursively check for Lambda directories with handler.py."""
            if not os.path.isdir(path):
                return
            for item in os.listdir(path):
                item_path = os.path.join(path, item)
                if os.path.isdir(item_path) and item not in excluded_dirs:
                    # Check if this is a Lambda directory (has handler.py)
                    handler_path = os.path.join(item_path, "handler.py")
                    if os.path.isfile(handler_path):
                        tests_dir = os.path.join(item_path, "tests")
                        test_file = os.path.join(tests_dir, "test_handler.py")
                        if not os.path.isfile(test_file):
                            violations.append(item_path)
                    else:
                        # Recurse into subdirectories
                        check_lambda_dir(item_path)

        check_lambda_dir(lambdas_dir)

        assert not violations, f"Lambda directories missing tests/test_handler.py: {violations}"
