"""Tests for the ONNX Runtime session bootstrap.

The image itself cannot be built or run where these tests run — no ARM64 host, no
onnxruntime wheel, no Lambda. That is exactly why the part with the actual decision in
it, :func:`ort_init.intra_op_threads`, is a pure function of an integer: the thread
sizing is the expensive thing to get wrong and the easy thing to test, and those two
facts should not be separated by a container boundary.

What is NOT covered here, stated plainly: that onnxruntime imports on ARM64, that the
wheel matches the base image's glibc, and that the session actually runs a model. The
Dockerfile's post-install `import onnxruntime` + provider assertion is what catches
those, at BUILD time, in CodeBuild — the earliest place they are observable at all.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

# Load ort_init from the image source tree by path. It lives in a Dockerfile's COPY
# source, not on any package path, and importing it by location is honest about that
# rather than adding an __init__.py that exists only to satisfy a test runner.
_MODULE_PATH = Path(__file__).resolve().parents[1] / "src" / "ort_init.py"
_spec = importlib.util.spec_from_file_location("ort_init_under_test", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
ort_init = importlib.util.module_from_spec(_spec)
sys.modules["ort_init_under_test"] = ort_init
_spec.loader.exec_module(ort_init)


class TestTheThreadCountFollowsLambdasCpuEntitlement:
    """One thread per FULL vCPU, where a vCPU is 1,792 MB of configured memory."""

    @pytest.mark.parametrize(
        ("memory_mb", "expected", "why"),
        [
            (128, 1, "far below one vCPU — still has to run, so the floor applies"),
            (1024, 1, "~0.57 vCPU: the case where the host-core default is worst"),
            (1769, 1, "the API_PARALLEL profile, just under a full vCPU"),
            (1792, 1, "exactly one vCPU"),
            (3583, 1, "one MB short of two vCPUs — floors, does not round up"),
            (3584, 2, "exactly two vCPUs"),
            (4096, 2, "the HEAVY profile the design names: 4096 MB -> 2 vCPU"),
            (10240, 5, "the Lambda maximum"),
        ],
    )
    def test_the_expected_thread_count(self, memory_mb: int, expected: int, why: str) -> None:
        assert ort_init.intra_op_threads(memory_mb) == expected, why

    def test_the_heavy_profile_gets_two_threads_as_the_design_states(self) -> None:
        """The design says `profile=LambdaProfiles.HEAVY  # 4096 MB -> 2 vCPU`.

        Pinned as its own test because that number is quoted in the design and a
        change to the ratio should fail against the document, not just against a
        parametrised row.
        """
        assert ort_init.intra_op_threads(4096) == 2

    def test_it_floors_rather_than_rounding(self) -> None:
        """Rounding up puts two threads on a 1.4-vCPU function.

        The cost is asymmetric: an unused fraction of a vCPU is idle capacity,
        while an oversubscribed pool actively slows the work it is doing.
        """
        assert ort_init.intra_op_threads(2500) == 1

    def test_the_ratio_is_the_documented_aws_constant(self) -> None:
        assert ort_init.LAMBDA_MB_PER_VCPU == 1792

    def test_the_floor_is_one_not_zero(self) -> None:
        """Zero is not a thread count ONNX Runtime accepts, and 0 in its API means
        'detect cores' — which is the behaviour this module removes."""
        assert ort_init.MIN_INTRA_OP_THREADS == 1
        assert ort_init.intra_op_threads(1) == 1


class TestItAcceptsBothShapesOfTheMemoryValue:
    """``context.memory_limit_in_mb`` gives an int; the env var gives a str."""

    def test_a_string_is_accepted(self) -> None:
        assert ort_init.intra_op_threads("4096") == 2

    def test_an_int_and_its_string_agree(self) -> None:
        assert ort_init.intra_op_threads(3584) == ort_init.intra_op_threads("3584")


class TestItRefusesRatherThanDefaulting:
    """A silent fallback reintroduces the unknown thread count, invisibly."""

    def test_a_non_numeric_value_is_refused(self) -> None:
        with pytest.raises(ValueError, match="integer number of megabytes"):
            ort_init.intra_op_threads("plenty")

    def test_none_is_refused(self) -> None:
        with pytest.raises(ValueError, match="integer number of megabytes"):
            ort_init.intra_op_threads(None)  # type: ignore[arg-type]

    def test_zero_and_negative_are_refused(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            ort_init.intra_op_threads(0)
        with pytest.raises(ValueError, match="must be positive"):
            ort_init.intra_op_threads(-1792)


class TestResolvingTheMemoryLimit:
    class _Context:
        def __init__(self, memory_limit_in_mb: int) -> None:
            self.memory_limit_in_mb = memory_limit_in_mb

    def test_the_context_is_preferred(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Unambiguous and always present on an invocation."""
        monkeypatch.setenv(ort_init.MEMORY_ENV_VAR, "1024")
        assert ort_init.resolve_memory_limit_mb(self._Context(4096)) == 4096

    def test_the_env_var_is_the_fallback_for_import_time_code(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ort_init.MEMORY_ENV_VAR, "3584")
        assert ort_init.resolve_memory_limit_mb() == 3584

    def test_a_context_without_the_attribute_falls_back_to_the_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A test double or a warm-path shim may not carry the attribute; the
        allocation is still knowable, so this is not a failure."""
        monkeypatch.setenv(ort_init.MEMORY_ENV_VAR, "2048")
        assert ort_init.resolve_memory_limit_mb(object()) == 2048

    def test_with_neither_source_it_refuses_rather_than_guessing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Guessing an entitlement outside Lambda would be a fiction, and the
        fiction would be indistinguishable from a correct reading."""
        monkeypatch.delenv(ort_init.MEMORY_ENV_VAR, raising=False)
        with pytest.raises(ValueError, match="Cannot determine"):
            ort_init.resolve_memory_limit_mb()


class TestOnnxruntimeIsImportedLazily:
    def test_the_module_imports_without_onnxruntime_installed(self) -> None:
        """This is the property that makes the rest of this file possible.

        onnxruntime is a large native dependency present only inside the built
        image. A module-scope import would make the thread-sizing logic — the part
        with the decision in it — untestable anywhere it can be tested.
        """
        assert "onnxruntime" not in sys.modules

    def test_building_session_options_is_where_the_import_happens(self) -> None:
        """Confirms the laziness is real rather than incidental: the call fails on
        the missing dependency, having got past argument handling."""
        with pytest.raises(ModuleNotFoundError, match="onnxruntime"):
            ort_init.build_session_options(4096)


class TestTheModuleContainsNoModelAndNoHandler:
    """The base image 'contains no model and no handler'."""

    def test_there_is_no_handler_entrypoint(self) -> None:
        """A `handler` here would make an incompletely-configured consumer image
        look runnable — the same reason the Dockerfile declares no CMD."""
        assert not hasattr(ort_init, "handler")

    def test_no_model_id_or_artifact_path_is_baked_in(self) -> None:
        """One image serves every model; a model constant here
        would make 'adding a model is one registry entry' false."""
        source = _MODULE_PATH.read_text()
        assert "dinov2" not in source.lower()
        assert ".onnx" not in source.replace("model_path", "")

    def test_the_dockerfile_declares_no_cmd(self) -> None:
        dockerfile = (_MODULE_PATH.parents[1] / "Dockerfile").read_text()
        code_lines = [
            line.strip()
            for line in dockerfile.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        assert not any(line.startswith("CMD") for line in code_lines)
        assert not any(line.startswith("ENTRYPOINT") for line in code_lines)
