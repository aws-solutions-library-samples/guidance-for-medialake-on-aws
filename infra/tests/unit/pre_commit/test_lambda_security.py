"""
Property-based tests for Lambda security validation script.

Lambda Security Pattern Detection
For any Lambda handler file containing eval(), exec(), or dynamic SQL execution,
the lambda-security hook SHALL report a violation with the line number.

"""

import importlib.util
import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Load the check_lambda_security module from scripts directory
_script_path = (
    Path(__file__).parent.parent.parent.parent.parent
    / "scripts"
    / "pre-commit"
    / "check-lambda-security.py"
)
_spec = importlib.util.spec_from_file_location("check_lambda_security", _script_path)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

check_file = _module.check_file


class TestLambdaSecurityDetection:
    """Test Lambda security pattern detection."""

    def test_detects_eval_usage(self) -> None:
        """eval() usage should be detected."""
        code = """
def handler(event, context):
    result = eval(event['code'])
    return result
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 1
        assert "eval()" in violations[0].message
        assert violations[0].line == 3

    def test_detects_exec_usage(self) -> None:
        """exec() usage should be detected."""
        code = """
def handler(event, context):
    exec(event['code'])
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 1
        assert "exec()" in violations[0].message

    def test_detects_dynamic_sql_concatenation(self) -> None:
        """Dynamic SQL with string concatenation should be detected."""
        code = """
def handler(event, context):
    cursor.execute("SELECT * FROM users WHERE id = " + event['id'])
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 1
        assert "Dynamic SQL" in violations[0].message

    def test_detects_dynamic_sql_fstring(self) -> None:
        """Dynamic SQL with f-string should be detected."""
        code = """
def handler(event, context):
    user_id = event['id']
    cursor.execute(f"SELECT * FROM users WHERE id = {user_id}")
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 1
        assert "Dynamic SQL" in violations[0].message

    def test_detects_unsafe_subprocess(self) -> None:
        """Unsafe subprocess with string concatenation should be detected."""
        code = """
import subprocess

def handler(event, context):
    subprocess.run("ls " + event['path'], shell=True)
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 1
        assert "subprocess" in violations[0].message.lower()

    def test_detects_hardcoded_secret(self) -> None:
        """Hardcoded secrets in variable assignments should be detected."""
        code = """
def handler(event, context):
    api_key = "sk-1234567890abcdef"  # pragma: allowlist secret
    return api_key
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 1
        assert "hardcoded secret" in violations[0].message.lower()

    def test_allows_parameterized_sql(self) -> None:
        """Parameterized SQL should not be flagged."""
        code = """
def handler(event, context):
    cursor.execute("SELECT * FROM users WHERE id = %s", (event['id'],))
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 0

    def test_allows_subprocess_with_list(self) -> None:
        """Subprocess with list arguments should not be flagged."""
        code = """
import subprocess

def handler(event, context):
    subprocess.run(["ls", "-la", event['path']])
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 0

    def test_allows_env_var_secrets(self) -> None:
        """Secrets from environment variables should not be flagged."""
        code = """
import os

def handler(event, context):
    api_key = os.environ.get("API_KEY")
    return api_key
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 0

    def test_allows_placeholder_secrets(self) -> None:
        """Placeholder values should not be flagged."""
        code = """
def handler(event, context):
    api_key = "PLACEHOLDER"  # pragma: allowlist secret
    password = "CHANGE_ME"  # pragma: allowlist secret
    token = ""
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) == 0


class TestNamesAreNotSecrets:
    """Constants that name an env var, header or regex are not secret values."""

    @staticmethod
    def _check(code: str) -> list:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            return check_file(Path(f.name))

    def test_allows_name_only_constants(self) -> None:
        code = (
            'HMAC_SECRET_ARN_ENV = "API_KEY_HMAC_SECRET_ARN"\n'
            'API_KEY_HEADER = "x-api-key"\n'
            'TOKEN_PATTERN = r"^[a-z]{1,64}$"\n'
            'KEY_SECRET_ARN_FIELD = "webhook_key_secret_arn"\n'
            'KEY_SECRET_ARN_VARIABLE = "WEBHOOK_KEY_SECRET_ARN"\n'
            'INTEGRATION_SECRETS_POLICY_NAME = "PipelineIntegrationSecrets"\n'
        )
        assert self._check(code) == []

    def test_a_literal_secret_under_a_name_only_suffix_name_is_not_exempt_when_lower_case(
        self,
    ) -> None:
        assert len(self._check('password_env = "hunter2-real-value"\n')) == 1

    def test_still_detects_planted_literal_secrets(self) -> None:
        # Values are assembled at run time so this file holds no secret-shaped literal.
        value = "-".join(["planted", "value", "0123456789"])
        names = ["API_KEY", "DB_PASSWORD", "CLIENT_SECRET", "auth_token"]
        code = "".join(f'{name} = "{value}"\n' for name in names)
        assert len(self._check(code)) == 4

    def test_allow_marker_exempts_only_its_own_line(self) -> None:
        code = (
            'HUB_TOKEN_PK = "PLATFORM#HUBTOKEN"  # lambda-security: not-a-secret (a key)\n'
            'API_KEY = "planted-value-0123456789"\n'
        )
        violations = self._check(code)
        assert [v.line for v in violations] == [2]

    def test_a_marker_on_a_continuation_line_covers_the_statement(self) -> None:
        code = 'HUB_TOKEN_PK = (\n    "PLATFORM#HUBTOKEN"  # lambda-security: not-a-secret (a key)\n)\n'
        assert self._check(code) == []


class TestPropertyBasedDetection:
    """Property-based tests for security detection."""

    # Python keywords to exclude from generated identifiers
    PYTHON_KEYWORDS = frozenset(
        [
            "if",
            "else",
            "elif",
            "for",
            "while",
            "def",
            "class",
            "return",
            "import",
            "from",
            "as",
            "try",
            "except",
            "finally",
            "with",
            "yield",
            "lambda",
            "pass",
            "break",
            "continue",
            "and",
            "or",
            "not",
            "in",
            "is",
            "None",
            "True",
            "False",
            "global",
            "nonlocal",
            "assert",
            "del",
            "raise",
            "async",
            "await",
        ]
    )

    @settings(max_examples=50)
    @given(
        func_name=st.sampled_from(["eval", "exec"]),
        arg_name=st.text(min_size=1, max_size=10, alphabet="abcdefghijklmnopqrstuvwxyz"),
    )
    def test_always_detects_eval_exec(self, func_name: str, arg_name: str) -> None:
        """Property: eval/exec usage is always detected regardless of argument name."""
        # Skip Python keywords which would cause syntax errors
        if arg_name in self.PYTHON_KEYWORDS:
            return

        code = f"""
def handler(event, context):
    result = {func_name}({arg_name})
    return result
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) >= 1
        assert any(func_name in v.message for v in violations)

    @settings(max_examples=50)
    @given(
        secret_type=st.sampled_from(["password", "secret", "api_key", "token"]),
        secret_value=st.text(
            min_size=8,
            max_size=32,
            alphabet="abcdefghijklmnopqrstuvwxyz0123456789",
        ),
    )
    def test_detects_various_secret_names(self, secret_type: str, secret_value: str) -> None:
        """Property: Various secret variable names are detected."""
        # Skip placeholder-like values
        if secret_value.upper() in ("PLACEHOLDER", "CHANGE_ME", "XXX"):
            return

        code = f"""
def handler(event, context):
    {secret_type} = "{secret_value}"
    return {secret_type}
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write(code)
            f.flush()
            violations = check_file(Path(f.name))

        assert len(violations) >= 1
        assert any("hardcoded secret" in v.message.lower() for v in violations)
