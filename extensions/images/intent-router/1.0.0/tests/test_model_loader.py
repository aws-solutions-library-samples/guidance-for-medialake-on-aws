"""Cold-start model acquisition: digest verification, ``/tmp`` reuse, thread sizing.

Every test here is for a failure that produces a *working* router rather than a broken one:

* a corrupt GGUF loads and generates, and the tokens become modality weights;
* a container that keeps a stale model after a re-pin serves old judgements indefinitely;
* a thread pool sized from the host's cores makes the function slower than single-threaded
  while looking like "llama.cpp is slow on ARM".

None of those raise anywhere, so each has to be caught here.

``llama_cpp`` is never imported: :class:`RouterSession.load` imports it inside the method
precisely so this file is runnable, and a test asserts that stays true.

One thing this file does NOT assert, and cannot: that the digest being verified is the digest
of the REVIEWED artifact. It is not — the GGUF is a merge-and-quantize output, which is not
byte-reproducible, so the registry pins the adapter instead and the build publishes whatever
digest it produced. The check here detects a corrupted download; the provenance record beside
the artifact is what links the bytes to a review.

"""

from __future__ import annotations

import hashlib
from pathlib import Path

import model_loader
import pytest
from model_loader import (
    LAMBDA_MB_PER_VCPU,
    MEMORY_ENV_VAR,
    ModelUnavailable,
    download_and_verify,
    n_threads,
    parse_s3_uri,
    resolve_memory_limit_mb,
)

PAYLOAD = b"GGUF-pretend-weights"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class _StubS3:
    """Minimal S3 client. Records calls so a test can assert a download did NOT happen."""

    def __init__(self, body: bytes = PAYLOAD, *, fail: Exception | None = None):
        self.body = body
        self.fail = fail
        self.downloads: list[tuple[str, str]] = []
        self.gets: list[tuple[str, str]] = []

    def download_file(self, bucket: str, key: str, path: str) -> None:
        self.downloads.append((bucket, key))
        if self.fail:
            raise self.fail
        Path(path).write_bytes(self.body)

    def get_object(self, Bucket: str, Key: str):  # noqa: N803 — boto3's own casing
        self.gets.append((Bucket, Key))
        if self.fail:
            raise self.fail

        class _Body:
            def __init__(self, data: bytes):
                self._data = data

            def read(self) -> bytes:
                return self._data

        return {"Body": _Body(self.body)}


class TestThreadSizing:
    def test_one_thread_per_full_vcpu_of_entitlement(self) -> None:
        """Lambda allocates one vCPU per 1,769 MB, proportionally below that."""
        assert LAMBDA_MB_PER_VCPU == 1769
        assert n_threads(1769) == 1
        assert n_threads(3538) == 2
        assert n_threads(10240) == 5

    def test_the_routers_profile_really_gets_five_threads(self) -> None:
        """The router runs on ``LambdaProfiles.VCPU_6`` — 10,240 MB, Lambda's ceiling.

        The 1769 constant, not the 1792 the ONNX base image uses, is what makes this correct
        at BOTH sizes: at 1792, 10,240 MB floors to five as well, but 3,538 MB (the previous
        ``VCPU_2`` sizing) floors to ONE on a function with two full vCPUs. The wrong constant
        is therefore invisible at the ceiling and halves the thread count anywhere below it,
        which is exactly the kind of bug that reappears the moment the profile is lowered for
        cost. Both sizes are asserted so that lowering it cannot quietly reintroduce it.
        """
        assert n_threads(10240) == 5
        assert n_threads(3538) == 2
        assert 3538 // 1792 == 1, "the wrong constant would silently halve the thread count"

    def test_it_floors_rather_than_rounds(self) -> None:
        """Rounding up puts two threads on a 1.4-vCPU function, which is the contention this
        exists to avoid. The cost is asymmetric: an unused fraction of a vCPU is idle
        capacity, an oversubscribed pool actively slows the work."""
        assert n_threads(2500) == 1
        assert n_threads(3537) == 1

    def test_a_small_function_still_gets_one_thread(self) -> None:
        """Zero threads is not a configuration llama.cpp accepts."""
        assert n_threads(512) == 1
        assert n_threads(128) == 1

    def test_a_string_is_accepted_because_that_is_what_the_env_var_gives(self) -> None:
        assert n_threads("3538") == 2

    def test_a_nonsense_value_is_refused_not_defaulted(self) -> None:
        """A silent fallback reintroduces the unknown-thread-count problem invisibly, which
        is the entire problem this function exists to remove."""
        for bad in ("plenty", None, "", 0, -1024):
            with pytest.raises(ValueError, match="memory_limit_mb"):
                n_threads(bad)


class TestResolvingTheMemoryAllocation:
    def test_the_context_wins_when_present(self) -> None:
        class _Ctx:
            memory_limit_in_mb = 3584

        assert resolve_memory_limit_mb(_Ctx()) == 3584

    def test_the_env_var_is_the_cold_start_fallback(self, monkeypatch) -> None:
        """Cold start runs at module import, where there is no context yet but the allocation
        is already fixed."""
        monkeypatch.setenv(MEMORY_ENV_VAR, "3538")
        assert resolve_memory_limit_mb() == 3538

    def test_neither_source_raises_rather_than_guessing(self, monkeypatch) -> None:
        """Guessing an entitlement would be a fiction, and it would be a fiction that
        silently mis-sizes the pool."""
        monkeypatch.delenv(MEMORY_ENV_VAR, raising=False)
        with pytest.raises(ValueError, match="Cannot determine"):
            resolve_memory_limit_mb()


class TestResolvingTheArtifactFromTheBundle:
    """The GGUF's pin comes from the manifest verified against ``bundleDigest``."""

    class _S3:
        def __init__(self, objects: dict[tuple[str, str], bytes]) -> None:
            self.objects = objects

        def get_object(self, Bucket: str, Key: str):  # noqa: N803 — boto3's own casing
            import io

            return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    @staticmethod
    def _bundle(
        files: dict[str, bytes],
    ) -> tuple[dict[str, str], "TestResolvingTheArtifactFromTheBundle._S3"]:
        import hashlib
        import json

        entries = sorted(
            (
                {"path": p, "sha256": hashlib.sha256(d).hexdigest(), "size": len(d)}
                for p, d in files.items()
            ),
            key=lambda e: e["path"].encode(),
        )
        raw = json.dumps(
            {"files": entries, "version": 1}, sort_keys=True, separators=(",", ":")
        ).encode()
        digest = hashlib.sha256(raw).hexdigest()
        prefix = f"models/i/1.0.0/bundles/sha256/{digest}/"
        env = {"MEDIALAKE_BUNDLE_URI": f"s3://art/{prefix}", "MEDIALAKE_BUNDLE_DIGEST": digest}
        return env, TestResolvingTheArtifactFromTheBundle._S3(
            {("art", prefix + "_bundle.json"): raw}
        )

    def test_the_gguf_pin_comes_from_the_verified_manifest(self) -> None:
        import hashlib

        env, s3 = self._bundle({"model.gguf": b"gguf"})
        ref = model_loader.resolve_artifact(env, s3_client=s3)
        assert ref.s3_uri == env["MEDIALAKE_BUNDLE_URI"] + "model.gguf"
        assert ref.sha256 == hashlib.sha256(b"gguf").hexdigest()

    def test_a_bundle_without_the_gguf_is_refused(self) -> None:
        env, s3 = self._bundle({"other.bin": b"x"})
        with pytest.raises(ModelUnavailable, match="no model.gguf"):
            model_loader.resolve_artifact(env, s3_client=s3)

    def test_a_manifest_that_is_not_the_digest_is_refused(self) -> None:
        env, s3 = self._bundle({"model.gguf": b"gguf"})
        env["MEDIALAKE_BUNDLE_DIGEST"] = "0" * 64
        with pytest.raises(ModelUnavailable, match="cannot be verified"):
            model_loader.resolve_artifact(env, s3_client=s3)

    def test_no_bundle_environment_is_refused(self) -> None:
        with pytest.raises(ModelUnavailable, match="cannot be verified"):
            model_loader.resolve_artifact({})


class TestParsingAnS3Uri:
    def test_a_well_formed_uri_splits(self) -> None:
        assert parse_s3_uri("s3://my-bucket/models/x/model.gguf") == (
            "my-bucket",
            "models/x/model.gguf",
        )

    def test_a_key_with_slashes_stays_whole(self) -> None:
        _bucket, key = parse_s3_uri("s3://b/a/b/c/model.gguf")
        assert key == "a/b/c/model.gguf"

    @pytest.mark.parametrize("bad", ["https://b/k", "b/k", "s3://", "s3://bucket", "s3:///key"])
    def test_a_malformed_uri_is_refused(self, bad: str) -> None:
        """Refused rather than coerced: a half-parsed URI produces a GetObject on an empty
        key whose NoSuchKey names neither the bucket nor the mistake."""
        with pytest.raises(ModelUnavailable):
            parse_s3_uri(bad)


class TestDownloadingAndVerifying:
    def test_a_verified_download_lands_at_the_destination(self, tmp_path) -> None:
        target = tmp_path / "model.gguf"
        s3 = _StubS3()
        assert download_and_verify("s3://b/k", DIGEST, str(target), s3_client=s3) == target
        assert target.read_bytes() == PAYLOAD
        assert s3.downloads == [("b", "k")]

    def test_a_digest_mismatch_is_refused_and_nothing_is_left_behind(self, tmp_path) -> None:
        """The file must not be renamed into place.

        A wrong-but-loadable GGUF runs and produces tokens, so leaving it where the reuse
        check would find it makes one bad download permanent for the life of the execution
        environment.
        """
        target = tmp_path / "model.gguf"
        s3 = _StubS3(body=b"different-bytes-entirely")
        with pytest.raises(ModelUnavailable, match="digest mismatch"):
            download_and_verify("s3://b/k", DIGEST, str(target), s3_client=s3)
        assert not target.exists()
        assert not list(tmp_path.glob("*.partial"))

    def test_the_error_names_both_digests(self, tmp_path) -> None:
        s3 = _StubS3(body=b"wrong")
        with pytest.raises(ModelUnavailable) as exc:
            download_and_verify("s3://b/k", DIGEST, str(tmp_path / "m.gguf"), s3_client=s3)
        assert DIGEST in str(exc.value)
        assert hashlib.sha256(b"wrong").hexdigest() in str(exc.value)

    def test_a_failed_download_is_refused_and_leaves_no_partial(self, tmp_path) -> None:
        target = tmp_path / "model.gguf"
        s3 = _StubS3(fail=RuntimeError("AccessDenied"))
        with pytest.raises(ModelUnavailable, match="could not download"):
            download_and_verify("s3://b/k", DIGEST, str(target), s3_client=s3)
        assert not list(tmp_path.glob("*"))


class TestTmpIsReusedButOnlyWhenTheDigestAgrees:
    def test_a_present_matching_file_is_not_redownloaded(self, tmp_path) -> None:
        """``/tmp`` survives for the life of an execution environment, so a warm container
        must not fetch 498 MB again."""
        target = tmp_path / "model.gguf"
        target.write_bytes(PAYLOAD)
        s3 = _StubS3()
        download_and_verify("s3://b/k", DIGEST, str(target), s3_client=s3)
        assert s3.downloads == []

    def test_a_present_stale_file_IS_redownloaded(self, tmp_path) -> None:
        """The reuse is gated on the digest, not on the file existing.

        A container that survived a deployment which re-pinned the model would otherwise keep
        serving the old weights, indefinitely and invisibly.
        """
        target = tmp_path / "model.gguf"
        target.write_bytes(b"weights-from-an-older-pin")
        s3 = _StubS3()
        download_and_verify("s3://b/k", DIGEST, str(target), s3_client=s3)
        assert s3.downloads == [("b", "k")]
        assert target.read_bytes() == PAYLOAD

    def test_the_download_goes_through_a_partial_sibling(self, tmp_path, monkeypatch) -> None:
        """So an interrupted transfer cannot leave a short file where the next invocation's
        reuse check finds it — which would make the two checks disagree: present, so skip the
        download, then fail the digest."""
        target = tmp_path / "model.gguf"
        seen: list[str] = []

        class _Recording(_StubS3):
            def download_file(self, bucket, key, path):
                seen.append(Path(path).name)
                super().download_file(bucket, key, path)

        download_and_verify("s3://b/k", DIGEST, str(target), s3_client=_Recording())
        assert seen == ["model.gguf.partial"]
        assert target.exists()


class TestThereIsNoRuntimePromptOverride:
    def test_load_prompt_is_gone(self) -> None:
        """Removed deliberately, and asserted so it does not come back.

        An earlier version read an optional prompt from S3 so the Prompts service could push a
        new one. That is wrong for THIS model: the prompt is the text the adapter was distilled
        against, so a pushed override moves the model off its training distribution and the
        failure is silent — it still answers, in the right shape, worse.

        The prompt lives in ``routing.load_prompt_text`` with its digest pinned by a test.
        Managing it from the Prompts service remains possible, but as a versioned artifact
        that ships WITH a re-distilled adapter, not as a value swapped under a fixed one.
        """
        assert not hasattr(model_loader, "load_prompt")

    def test_the_loader_does_not_read_a_prompt_from_s3(self) -> None:
        import ast

        tree = ast.parse(open(model_loader.__file__, encoding="utf-8").read())  # noqa: SIM115, PTH123
        calls = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert "get_object" not in calls, (
            "the loader fetches an object other than the model; a prompt override is exactly "
            "what must not exist here"
        )


class TestTheModuleIsImportableWithoutLlamaCpp:
    def test_the_native_import_is_inside_the_methods_that_need_it(self) -> None:
        """The structural guarantee that makes this file runnable.

        Walked as an AST rather than searched as text, because the docstrings discuss
        ``llama_cpp`` and a substring check would match the prose.
        """
        import ast

        tree = ast.parse(open(model_loader.__file__, encoding="utf-8").read())  # noqa: SIM115, PTH123
        module_level: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                module_level.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                module_level.add(node.module.split(".")[0])
        assert "llama_cpp" not in module_level
        assert "boto3" not in module_level, (
            "boto3 at module scope makes this file unimportable wherever it is absent, and "
            "the client is only needed on the paths that touch S3"
        )
        # Guard the guard.
        assert "hashlib" in module_level
