"""Classification-matrix tests for the contract error classes.

Covers the pre-push classification matrix:

* Every known exception type / name / botocore code / HTTP status maps to
  its contract class with ``classified=True``.
* Unrecognised exceptions map to ``NodeExecutionError`` with
  ``classified=False``.
* The Python class definitions stay in lockstep with
  ``contracts/errors/error-classes.json`` (names, retryability, aliases).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from medialake_node_core.errors import (
    CONTRACT_ERROR_CLASSES,
    NodeContractError,
    NodeCredentialError,
    NodeExecutionError,
    NodePermanentError,
    NodeThrottledError,
    NodeTimeoutError,
    NodeTransientError,
    build_contract_error,
    classify_error,
)
from medialake_node_core.s3_helpers import PrefixViolationError
from medialake_node_core.secrets import SecretResolutionError

_CONTRACT_FILE = (
    Path(__file__).resolve().parents[2].parent / "contracts" / "errors" / "error-classes.json"
)


# ---------------------------------------------------------------------------
# Contract lockstep — Python classes mirror contracts/errors/error-classes.json
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> dict:
    if not _CONTRACT_FILE.exists():
        pytest.skip("contracts/ not present")
    return json.loads(_CONTRACT_FILE.read_text())


class TestContractLockstep:
    """The class definitions must match the wire contract file."""

    def test_exactly_six_contract_classes(self, registry: dict) -> None:
        contract_names = {c["name"] for c in registry["classes"]}
        python_names = {cls.__name__ for cls in CONTRACT_ERROR_CLASSES}
        assert python_names == contract_names

    def test_retryability_matches_contract(self, registry: dict) -> None:
        by_name = {cls.__name__: cls for cls in CONTRACT_ERROR_CLASSES}
        for entry in registry["classes"]:
            assert by_name[entry["name"]].retryable is entry["retryable"], entry["name"]

    def test_contract_aliases_classify_by_name(self, registry: dict) -> None:
        """Every alias in the contract file classifies to its class.

        Aliases are matched by exception *class name*, so we synthesise a
        type per alias. HTTP pseudo-aliases (Http429/Http5xx/...) are
        status-based in Python and are covered separately below.
        """
        by_name = {cls.__name__: cls for cls in CONTRACT_ERROR_CLASSES}
        for entry in registry["classes"]:
            expected = by_name[entry["name"]]
            for alias in entry.get("aliases", []):
                if alias.startswith("Http"):
                    continue  # status-code heuristics, tested below
                exc_type = type(alias, (Exception,), {})
                error_class, classified = classify_error(exc_type("boom"))
                assert classified is True, alias
                assert error_class is expected, f"{alias} -> {error_class.__name__}"


# ---------------------------------------------------------------------------
# Classification matrix — types, names, botocore codes, HTTP statuses
# ---------------------------------------------------------------------------


class _FakeBotoError(Exception):
    """Duck-typed botocore ClientError (has a ``response`` dict)."""

    def __init__(self, code: str) -> None:
        super().__init__(f"An error occurred ({code})")
        self.response = {"Error": {"Code": code, "Message": "x"}}


class _FakeHttpError(Exception):
    """Duck-typed requests.HTTPError (has ``response.status_code``)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")

        class _Resp:
            status_code = status

        self.response = _Resp()


class TestClassificationMatrix:
    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            # stdlib types
            (TimeoutError("t"), NodeTimeoutError),
            (ConnectionError("c"), NodeTransientError),
            (ConnectionResetError("cr"), NodeTransientError),  # subclass of ConnectionError
            (ValueError("v"), NodePermanentError),
            # middleware-local errors
            (SecretResolutionError("api_key", "not found"), NodeCredentialError),
            (
                PrefixViolationError(bucket="b", key="k", expected_prefix="p/"),
                NodeContractError,
            ),
            # name-based aliases
            (type("ThrottlingError", (Exception,), {})("x"), NodeThrottledError),
            (type("TooManyRequestsException", (Exception,), {})("x"), NodeThrottledError),
            (type("ServiceUnavailableError", (Exception,), {})("x"), NodeTransientError),
            (type("ValidationError", (Exception,), {})("x"), NodeContractError),
            (type("NotFoundError", (Exception,), {})("x"), NodePermanentError),
        ],
    )
    def test_known_exceptions_classify(self, exc: BaseException, expected: type) -> None:
        error_class, classified = classify_error(exc)
        assert error_class is expected
        assert classified is True

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            ("ThrottlingException", NodeThrottledError),
            ("TooManyRequestsException", NodeThrottledError),
            ("ServiceUnavailable", NodeTransientError),
            ("InternalServerError", NodeTransientError),
            ("AccessDenied", NodeCredentialError),
            ("AccessDeniedException", NodeCredentialError),
            ("ExpiredTokenException", NodeCredentialError),
        ],
    )
    def test_botocore_codes_classify(self, code: str, expected: type) -> None:
        error_class, classified = classify_error(_FakeBotoError(code))
        assert error_class is expected
        assert classified is True

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (429, NodeThrottledError),
            (500, NodeTransientError),
            (503, NodeTransientError),
            (599, NodeTransientError),
            (401, NodeCredentialError),
            (403, NodeCredentialError),
        ],
    )
    def test_http_statuses_classify(self, status: int, expected: type) -> None:
        error_class, classified = classify_error(_FakeHttpError(status))
        assert error_class is expected
        assert classified is True

    def test_contract_errors_classify_as_themselves(self) -> None:
        for cls in CONTRACT_ERROR_CLASSES:
            error_class, classified = classify_error(cls("already contract"))
            assert error_class is cls
            assert classified is True

    def test_subclass_of_contract_error_classifies_to_base(self) -> None:
        class MyPermanentError(NodePermanentError):
            pass

        error_class, classified = classify_error(MyPermanentError("x"))
        assert error_class is NodePermanentError
        assert classified is True


# ---------------------------------------------------------------------------
# Unclassified catch-all
# ---------------------------------------------------------------------------


class TestUnclassifiedCatchAll:
    @pytest.mark.parametrize(
        "exc",
        [
            RuntimeError("nope"),
            OSError("nope"),
            type("WeirdVendorError", (Exception,), {})("nope"),
        ],
    )
    def test_unknown_exceptions_are_unclassified(self, exc: BaseException) -> None:
        error_class, classified = classify_error(exc)
        assert error_class is NodeExecutionError
        assert classified is False

    @pytest.mark.parametrize(
        "exc", [KeyError("k"), TypeError("t"), AttributeError("a")], ids=lambda e: type(e).__name__
    )
    def test_handler_bugs_are_unclassified_and_not_retried(self, exc: BaseException) -> None:
        """A handler bug fails identically on every attempt: permanent, still a guess."""
        error_class, classified = classify_error(exc)
        assert error_class is NodePermanentError
        assert classified is False

    def test_json_decode_error_is_retried_not_permanent(self) -> None:
        """More often a truncated response than bad input — beats its ValueError base."""
        error_class, classified = classify_error(json.JSONDecodeError("truncated", "", 0))
        assert error_class is NodeExecutionError
        assert classified is False

    def test_catch_all_is_retryable(self) -> None:
        """AC 3: the catch-all is retryable (SFN caps it at 3 attempts)."""
        assert NodeExecutionError.retryable is True

    def test_explicit_node_execution_error_stays_unclassified(self) -> None:
        error_class, classified = classify_error(NodeExecutionError("manual"))
        assert error_class is NodeExecutionError
        assert classified is False


# ---------------------------------------------------------------------------
# build_contract_error — classifier evidence for error.json context
# ---------------------------------------------------------------------------


class TestBuildContractError:
    def test_carries_original_error_name(self) -> None:
        _, _, context = build_contract_error(RuntimeError("x"))
        assert context["original_error"] == "RuntimeError"

    def test_carries_boto_code(self) -> None:
        error_class, classified, context = build_contract_error(
            _FakeBotoError("ThrottlingException"),
        )
        assert error_class is NodeThrottledError
        assert classified is True
        assert context["aws_error_code"] == "ThrottlingException"

    def test_carries_http_status(self) -> None:
        error_class, classified, context = build_contract_error(_FakeHttpError(503))
        assert error_class is NodeTransientError
        assert classified is True
        assert context["http_status"] == 503


class TestBuildContractErrorTable:
    """``exc.table`` (a batch outcome table) reaches the error.json context, structured."""

    def test_carries_the_outcome_table_of_a_failed_entity_batch(self) -> None:
        from medialake_node_core.entity_batch import REJECTED, EntityBatchFailed, OperationOutcome

        outcomes = [
            OperationOutcome(
                ref="a",
                operation="create",
                entity="",
                status=REJECTED,
                code="ENTITY_TOO_LARGE",
                cause="big",
            ),
            OperationOutcome(ref="b", operation="create", entity="e-2", status="applied"),
        ]
        exc = EntityBatchFailed(outcomes)
        _, classified, context = build_contract_error(exc)
        assert classified is True
        assert context["table"] == exc.table
        assert context["table"][0] == {
            "ref": "a",
            "operation": "create",
            "entity": "",
            "status": REJECTED,
            "code": "ENTITY_TOO_LARGE",
            "cause": "big",
        }

    def test_the_context_holds_copies_not_the_exceptions_rows(self) -> None:
        exc = RuntimeError("x")
        exc.table = [{"ref": "a"}]  # type: ignore[attr-defined]
        _, _, context = build_contract_error(exc)
        context["table"][0]["ref"] = "changed"
        assert exc.table == [{"ref": "a"}]  # type: ignore[attr-defined]

    def test_non_dict_rows_are_dropped(self) -> None:
        exc = RuntimeError("x")
        exc.table = [{"ref": "a"}, "not a row", 3]  # type: ignore[attr-defined]
        _, _, context = build_contract_error(exc)
        assert context["table"] == [{"ref": "a"}]

    @pytest.mark.parametrize("table", [None, "text", {"ref": "a"}, 7])
    def test_a_table_that_is_not_a_list_is_ignored(self, table: object) -> None:
        exc = RuntimeError("x")
        exc.table = table  # type: ignore[attr-defined]
        _, _, context = build_contract_error(exc)
        assert "table" not in context

    def test_an_exception_without_a_table_has_no_table_key(self) -> None:
        _, _, context = build_contract_error(RuntimeError("x"))
        assert "table" not in context


# ---------------------------------------------------------------------------
# Subject-resolution refusals (medialake_node_core.assets)
# ---------------------------------------------------------------------------


class TestSubjectErrorClassification:
    """A subject refusal must be PERMANENT; an Asset Service 5xx must not be.

    Regression for a real defect. The typed ``Subject*Error`` classes derive from
    ``RuntimeError``, which matches no name alias, no type alias, no boto code and
    no HTTP status — so every one of them fell to the UNCLASSIFIED catch-all
    ``NodeExecutionError``. That is ``retryable = True`` AND it is listed in the
    ASL's ``ErrorEquals``, so Step Functions burned the whole attempt budget
    retrying a node whose representation did not exist, was in Glacier, or which
    the caller was not entitled to read — none of which a retry can change, and at
    HEAVY sizing (4096 MB / 15 min) for the proxy nodes.

    It also reported ``classified=False`` — "we do not know what this was" — for a
    failure the accessor had just identified exactly, which defeated the point of
    introducing the typed errors.
    """

    PERMANENT = (
        "SubjectUnavailableError",
        "SubjectUnresolvedError",
        "SubjectArchivedError",
        "SubjectAmbiguousError",
        "SubjectDeniedError",
    )

    @pytest.mark.parametrize("name", PERMANENT)
    def test_refusals_are_permanent_and_classified(self, name: str) -> None:
        from medialake_node_core import assets

        exc = getattr(assets, name)("boom", asset_id="a-1", accepts=["source/original"])
        error_class, classified, context = build_contract_error(exc)

        assert error_class is NodePermanentError, (
            f"{name} classified as {error_class.__name__}; a refusal a retry cannot "
            "fix must not be retryable"
        )
        assert classified is True, f"{name} must not report as an unknown error"
        assert context["original_error"] == name, (
            "the specific refusal must survive into error.json, or an operator sees "
            "only 'NodePermanentError' and cannot tell absent from denied"
        )

    def test_service_failure_stays_transient(self) -> None:
        """A 5xx is a fact about the SERVICE, not about the asset.

        ``HttpClient`` has already exhausted its own 5xx backoff, so this buys one
        bounded Step Functions attempt — the window a rolling Asset Service deploy
        needs. Classifying it permanent would turn a blip into a failed pipeline.
        """
        from medialake_node_core.assets import SubjectServiceError

        error_class, classified, _ = build_contract_error(
            SubjectServiceError("503", asset_id="a-1", accepts=["source/original"]),
        )
        assert error_class is NodeTransientError
        assert classified is True

    def test_service_failure_is_not_confused_with_absence(self) -> None:
        """The two must not share a class, or the classifier cannot separate them."""
        from medialake_node_core.assets import (
            SubjectServiceError,
            SubjectUnresolvedError,
        )

        assert not issubclass(SubjectUnresolvedError, SubjectServiceError)
        assert not issubclass(SubjectServiceError, SubjectUnresolvedError)
        service, _, _ = build_contract_error(
            SubjectServiceError("x", asset_id="a", accepts=[]),
        )
        absent, _, _ = build_contract_error(
            SubjectUnresolvedError("x", asset_id="a", accepts=[]),
        )
        assert service is not absent


# ---------------------------------------------------------------------------
# Models Service failures (medialake_node_core.models.ModelInvocationError)
# ---------------------------------------------------------------------------


class TestModelsServiceErrorClassification:
    """A Models Service refusal is classified by the status the client recorded.

    Regression for a real defect. ``ModelInvocationError`` carries ``status_code`` as its
    own attribute, and the classifier only read a requests-style ``exc.response``, so
    "Model reference 'twelvelabs/pegasus1.5' not found" (a 404 on a deployment with no
    TwelveLabs provider) fell to the retryable catch-all: three attempts and about 3.6
    minutes of backoff for a configuration error, reported ``classified: false``.
    """

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (400, NodePermanentError),
            (404, NodePermanentError),
            (409, NodePermanentError),
            (422, NodePermanentError),
            (401, NodeCredentialError),
            (403, NodeCredentialError),
            (429, NodeThrottledError),
            (500, NodeTransientError),
            (503, NodeTransientError),
        ],
    )
    def test_the_status_decides_the_class(self, status: int, expected: type) -> None:
        from medialake_node_core.models import ModelInvocationError

        exc = ModelInvocationError("refused", code="X", status_code=status)
        error_class, classified = classify_error(exc)
        assert error_class is expected
        assert classified is True

    def test_an_unknown_model_reference_is_permanent_and_explained(self) -> None:
        from medialake_node_core.models import ModelInvocationError

        exc = ModelInvocationError(
            "Model reference 'twelvelabs/pegasus1.5' not found",
            code="MODEL_NOT_FOUND",
            status_code=404,
        )
        error_class, classified, context = build_contract_error(exc)
        assert error_class is NodePermanentError
        assert classified is True
        assert context == {
            "original_error": "ModelInvocationError",
            "http_status": 404,
            "models_error_code": "MODEL_NOT_FOUND",
        }

    def test_a_client_side_misconfiguration_without_a_status_stays_unclassified(self) -> None:
        """No status means the request never reached the service (an empty model
        reference, a missing library); this change does not guess at those."""
        from medialake_node_core.models import ModelInvocationError

        error_class, classified = classify_error(ModelInvocationError("model reference empty"))
        assert error_class is NodeExecutionError
        assert classified is False

    def test_a_bare_404_from_another_client_stays_unclassified(self) -> None:
        """Only the Models client: a generic 404 can be read-after-write lag elsewhere."""
        error_class, classified = classify_error(_FakeHttpError(404))
        assert error_class is NodeExecutionError
        assert classified is False


# ---------------------------------------------------------------------------
# Contract tables — the code tables ARE the contract file's tables
# ---------------------------------------------------------------------------


class TestContractTables:
    """errors.py holds the same tables as contracts/errors/error-classes.json.

    Exact equality, not "covers": a rule added only in code is as much drift as
    one added only to the contract. The JS middleware runs the same check.
    """

    @staticmethod
    def _per_class(registry: dict, key: str) -> dict[str, str]:
        return {value: c["name"] for c in registry["classes"] for value in c.get(key, [])}

    def test_name_aliases_match(self, registry: dict) -> None:
        from medialake_node_core import errors

        code = {name: cls.__name__ for name, cls in errors._NAME_ALIASES.items()}
        assert code == self._per_class(registry, "aliases")

    def test_aws_codes_match(self, registry: dict) -> None:
        from medialake_node_core import errors

        code = {name: cls.__name__ for name, cls in errors._BOTO_CODE_ALIASES.items()}
        assert code == self._per_class(registry, "awsErrorCodes")

    def test_http_statuses_match(self, registry: dict) -> None:
        from medialake_node_core import errors

        code = {str(s): cls.__name__ for s, cls in errors._HTTP_STATUS_EXACT.items()}
        for status_range, cls in errors._HTTP_STATUS_RANGES:
            assert status_range == range(status_range.start, status_range.start + 100)
            code[f"{status_range.start // 100}xx"] = cls.__name__
        assert code == self._per_class(registry, "httpStatus")

    def test_unclassified_lists_match(self, registry: dict) -> None:
        from medialake_node_core import errors

        unclassified = registry["classification"]["unclassified"]
        assert errors._UNCLASSIFIED_RETRYABLE == frozenset(unclassified["retryable"])
        assert errors._UNCLASSIFIED_NON_RETRYABLE == frozenset(unclassified["nonRetryable"])

    def test_models_rule_matches(self, registry: dict) -> None:
        from medialake_node_core import errors

        models = registry["classification"]["modelsService"]
        assert errors._MODELS_ERROR_NAME == models["errorName"]
        assert errors._MODELS_OTHER_CLIENT_ERROR.__name__ == models["otherClientErrorClass"]


class TestHttpStatusRules:
    @pytest.mark.parametrize(
        ("status", "expected", "classified"),
        [
            (400, NodePermanentError, True),
            (422, NodePermanentError, True),
            (408, NodeTimeoutError, True),
            (429, NodeThrottledError, True),
            (401, NodeCredentialError, True),
            (503, NodeTransientError, True),
            # Read-after-write lag / optimistic concurrency: a retry can clear these.
            (404, NodeExecutionError, False),
            (409, NodeExecutionError, False),
        ],
    )
    def test_generic_http_status(self, status: int, expected: type, classified: bool) -> None:
        assert classify_error(_FakeHttpError(status)) == (expected, classified)

    def test_models_4xx_outside_the_table_is_permanent(self) -> None:
        from medialake_node_core.models import ModelInvocationError

        exc = ModelInvocationError("not found", status_code=404)
        assert classify_error(exc) == (NodePermanentError, True)

    def test_models_408_is_a_timeout(self) -> None:
        from medialake_node_core.models import ModelInvocationError

        assert classify_error(ModelInvocationError("slow", status_code=408))[0] is NodeTimeoutError

    @pytest.mark.parametrize("name", ["ReadTimeout", "ReadTimeoutError", "ConnectTimeoutError"])
    def test_client_library_timeouts(self, name: str) -> None:
        assert classify_error(type(name, (OSError,), {})("t")) == (NodeTimeoutError, True)


class TestRaiseForStatus:
    class _Resp:
        def __init__(self, status: int, text: str = "") -> None:
            self.status_code = status
            self.text = text

    def test_success_returns(self) -> None:
        from medialake_node_core.errors import raise_for_status

        assert raise_for_status(self._Resp(204)) is None

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (400, NodePermanentError),
            (429, NodeThrottledError),
            (403, NodeCredentialError),
            (502, NodeTransientError),
            (404, NodeExecutionError),
        ],
    )
    def test_raises_the_contract_class(self, status: int, expected: type) -> None:
        from medialake_node_core.errors import raise_for_status

        with pytest.raises(expected) as info:
            raise_for_status(
                self._Resp(status, "body"), service="Entity Service", action="creating"
            )
        assert info.value.status_code == status
        assert str(info.value) == f"Entity Service returned HTTP {status} creating: body"
        # What it raised classifies the same way when it reaches the boundary.
        assert classify_error(info.value)[0] is expected

    def test_body_excerpt_is_bounded(self) -> None:
        from medialake_node_core.errors import raise_for_status

        with pytest.raises(NodePermanentError) as info:
            raise_for_status(self._Resp(400, "x" * 5000))
        assert len(str(info.value)) < 600
