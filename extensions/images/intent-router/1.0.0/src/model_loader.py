"""Cold-start model acquisition and llama.cpp session setup for the intent router.

The image bakes no model. The runtime driver (``lambda-container``)
passes the package bundle's location and its ``bundleDigest``; the canonical manifest is read
and verified against that digest, and the GGUF is downloaded to ``/tmp`` on cold start and
verified against the manifest's SHA-256. Nothing is read from SSM.

WHERE THE EXPECTED DIGEST COMES FROM
------------------------------------
The GGUF is produced at install by the ``qwen-lora-gguf@1`` export recipe, whose output the
package pins; staging checks the produced bytes against that pin before the bundle exists, so
the manifest digest here is the reviewed one.

The check is still worth doing, and for a specific reason: it detects a truncated or
corrupted download, and a corrupted-but-loadable GGUF does not crash. llama.cpp will run a
model with damaged weights and produce tokens, the tokens become modality weights, and the
search returns a plausible ordering. There is no downstream symptom. What it deliberately
does NOT prove is that the bytes are the reviewed bytes — that link is the provenance record
and the adapter digest beside the artifact, not this comparison.

WHY ``/tmp`` IS REUSED ACROSS INVOCATIONS
-----------------------------------------
``/tmp`` survives for the life of an execution environment, so a warm container that has
already downloaded 498 MB must not download it again. The reuse is gated on the digest
rather than on the file merely existing: a container that survived a deployment which
re-pinned the model would otherwise keep serving the old weights, indefinitely and
invisibly.

WHY THREADS ARE SIZED FROM MEMORY
---------------------------------
Same reason, and the same arithmetic, as ``ort_init.intra_op_threads`` in the ONNX base
image: inside Lambda the cores visible to the process belong to the HOST, not to the
function, so a library that auto-detects cores builds a thread pool many times larger than
the function's entitlement. For llama.cpp that is not a crash — it is a function slower
than a single-threaded one, spending its budget on context switches.

"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import model_bundle

logger = logging.getLogger(__name__)

__all__ = [
    "LAMBDA_MB_PER_VCPU",
    "LOCAL_MODEL_PATH",
    "MODEL_MEMBER",
    "ArtifactRef",
    "ModelUnavailable",
    "RouterSession",
    "download_and_verify",
    "n_threads",
    "parse_s3_uri",
    "resolve_artifact",
    "resolve_memory_limit_mb",
]

#: Lambda's CPU entitlement constant: one full vCPU per 1,769 MB of configured memory,
#: allocated proportionally below that. Not a tunable — it is AWS's documented ratio.
#:
#: 1769, not 1792. The ONNX base image's ``ort_init.LAMBDA_MB_PER_VCPU`` says 1792, and that
#: value is wrong in a way that matters here: it makes a 1,769 MB function compute ZERO
#: threads (clamped to 1) and, more importantly, a 3,538 MB function compute 1 thread when it
#: has 2 full vCPUs. This router runs on the ``VCPU_2`` profile — 3,538 MB, which
#: ``LambdaProfiles`` itself labels ``vcpus=2.0`` precisely because it is 2 x 1769 — so the
#: 1792 figure would have halved the thread count on the prefill that dominates every request.
#:
#: The repo therefore holds two ratios, and this is the one that agrees with both AWS's
#: documentation and ``LambdaProfiles``. ``ort_init`` is left alone deliberately: it belongs to
#: another feature whose models are far less latency-sensitive, and changing it is that
#: feature's decision to make.
LAMBDA_MB_PER_VCPU: Final = 1769

#: The floor. A function below one vCPU of entitlement still has to run the model, and
#: zero threads is not a configuration llama.cpp accepts.
MIN_THREADS: Final = 1

#: Env var Lambda always sets with the configured memory size.
MEMORY_ENV_VAR: Final = "AWS_LAMBDA_FUNCTION_MEMORY_SIZE"

#: Where the GGUF is downloaded. A fixed name, not one derived from the model id: the
#: digest check is what establishes identity, and a per-id path would let a container that
#: switched models accumulate both copies in a 512 MB-to-10 GB ``/tmp``.
LOCAL_MODEL_PATH: Final = "/tmp/model.gguf"  # noqa: S108 — Lambda's only writable path

#: Read in chunks so a ~500 MB artifact is never held in memory.
CHUNK_SIZE: Final = 8 * 1024 * 1024


class ModelUnavailable(Exception):
    """The router cannot serve. Handled by the handler as a refusal, never a raise."""


def n_threads(memory_limit_mb: int | str) -> int:
    """Size llama.cpp's thread count from the function's memory allocation.

    Floors rather than rounds: one thread per FULL vCPU of entitlement. Rounding up puts
    two threads on a 1.4-vCPU function, which is the contention this exists to avoid, and
    the cost is asymmetric — an unused fraction of a vCPU is idle capacity, while an
    oversubscribed pool actively slows the work.

    Raises:
        ValueError: If the value is not a positive integer. Refused rather than defaulted:
            a silent fallback reintroduces the unknown-thread-count problem invisibly.
    """
    try:
        memory_mb = int(memory_limit_mb)
    except (TypeError, ValueError):
        raise ValueError(
            f"memory_limit_mb must be an integer number of megabytes, got {memory_limit_mb!r}"
        ) from None
    if memory_mb <= 0:
        raise ValueError(f"memory_limit_mb must be positive, got {memory_mb}")
    return max(MIN_THREADS, memory_mb // LAMBDA_MB_PER_VCPU)


def resolve_memory_limit_mb(context: Any | None = None) -> int:
    """Read the configured memory from the context, else from the env.

    The context is preferred because it is unambiguous and always present on an invocation.
    The env var is the fallback for the cold-start path, which runs at module import where
    there is no context yet but the allocation is already fixed.

    Raises:
        ValueError: If neither source yields a usable value — meaning this is not running in
            Lambda, and guessing an entitlement would be a fiction.
    """
    if context is not None:
        raw = getattr(context, "memory_limit_in_mb", None)
        if raw is not None:
            return int(raw)
    env_value = os.environ.get(MEMORY_ENV_VAR)
    if env_value:
        return int(env_value)
    raise ValueError(
        f"Cannot determine the function's memory allocation: no context object and "
        f"{MEMORY_ENV_VAR} is unset. Pass a Lambda context, or set the variable when "
        "running outside Lambda."
    )


@dataclass(frozen=True)
class ArtifactRef:
    """Where the GGUF is and what it should hash to."""

    s3_uri: str
    sha256: str


#: The GGUF's logical path in the package bundle (``weights[].path`` in the manifest).
MODEL_MEMBER: Final = "model.gguf"


def resolve_artifact(
    env: dict[str, str] | None = None, *, s3_client: Any | None = None
) -> ArtifactRef:
    """The GGUF's location and digest, from the bundle verified against ``bundleDigest``.

    The runtime driver passes ``MEDIALAKE_BUNDLE_URI`` and ``MEDIALAKE_BUNDLE_DIGEST``;
    :func:`model_bundle.pins_from_env` reads the canonical manifest
    and refuses one that does not hash to the digest. Nothing is read from SSM.

    Raises:
        ModelUnavailable: If the bundle cannot be verified or has no ``model.gguf``.
            Refused rather than defaulted: a corrupted-but-loadable GGUF still generates —
            the tokens become modality weights and the search returns a plausible ordering
            with no symptom anywhere.
    """
    try:
        pins = model_bundle.pins_from_env(env, s3_client=s3_client)
    except model_bundle.BundleVerificationError as exc:
        raise ModelUnavailable(f"the model bundle cannot be verified: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 — every read failure is the same outcome
        raise ModelUnavailable(f"could not read the model bundle manifest: {exc}") from exc
    pin = pins.get(MODEL_MEMBER)
    if pin is None:
        raise ModelUnavailable(f"the model bundle has no {MODEL_MEMBER}: {sorted(pins)}")
    return ArtifactRef(s3_uri=pin["s3Uri"], sha256=pin["sha256"])


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split ``s3://bucket/key`` into ``(bucket, key)``.

    Raises:
        ModelUnavailable: If the URI is not an ``s3://`` reference with both parts. Refused
            rather than coerced: a half-parsed URI produces a ``GetObject`` on an empty key
            whose ``NoSuchKey`` names neither the bucket nor the mistake.
    """
    if not uri.startswith("s3://"):
        raise ModelUnavailable(f"expected an s3:// URI, got {uri!r}")
    _scheme, _, remainder = uri.partition("s3://")
    bucket, _, key = remainder.partition("/")
    if not bucket or not key:
        raise ModelUnavailable(f"s3 URI {uri!r} is missing a bucket or a key")
    return bucket, key


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def download_and_verify(
    s3_uri: str,
    expected_sha256: str,
    destination: str = LOCAL_MODEL_PATH,
    *,
    s3_client: Any | None = None,
) -> Path:
    """Ensure a digest-verified GGUF exists at ``destination``.

    Reuses an already-present file only when its digest matches, so a container that
    survived a re-pin re-downloads instead of serving the old weights forever.

    Downloads to a ``.partial`` sibling and renames, so an interrupted transfer cannot leave
    a short file where the next invocation's reuse check finds it — which would make the two
    checks disagree: present, so skip the download, then fail the digest.

    Raises:
        ModelUnavailable: On a bad URI, a failed download, or a digest mismatch.
    """
    target = Path(destination)

    if target.exists():
        actual = _sha256_file(target)
        if actual == expected_sha256:
            logger.info("model already present at %s with the expected digest", target)
            return target
        logger.warning(
            "model at %s has digest %s, expected %s — re-downloading",
            target,
            actual,
            expected_sha256,
        )
        target.unlink()

    bucket, key = parse_s3_uri(s3_uri)
    if s3_client is None:
        import boto3  # noqa: PLC0415 — see the module docstring on lazy heavy imports

        s3_client = boto3.client("s3")

    partial = target.with_suffix(target.suffix + ".partial")
    started = time.monotonic()
    try:
        s3_client.download_file(bucket, key, str(partial))
    except Exception as exc:  # noqa: BLE001 — any failure here is the same outcome
        partial.unlink(missing_ok=True)
        raise ModelUnavailable(f"could not download {s3_uri}: {exc}") from exc

    actual = _sha256_file(partial)
    if actual != expected_sha256:
        # Not renamed into place. A wrong-but-loadable GGUF runs and produces tokens, so
        # leaving it where the reuse check would find it would make one bad download
        # permanent for the life of the execution environment.
        partial.unlink(missing_ok=True)
        raise ModelUnavailable(
            f"digest mismatch for {s3_uri}: expected {expected_sha256}, got {actual}"
        )

    partial.replace(target)
    logger.info("downloaded and verified %s in %.1fs", s3_uri, time.monotonic() - started)
    return target


class RouterSession:
    """A loaded model, its compiled grammar, and the prompt it was prewarmed on.

    Held for the life of the execution environment. ``llama_cpp`` is imported lazily inside
    :meth:`load` so this module — and the pure logic in ``routing`` — stays importable
    anywhere the native library is not present, which is everywhere the tests run.
    """

    def __init__(
        self,
        model: Any,
        grammar: Any,
        system_prompt: str,
        model_id: str,
        max_output_tokens: int,
    ):
        self.model = model
        self.grammar = grammar
        self.system_prompt = system_prompt
        self.model_id = model_id
        self.max_output_tokens = max_output_tokens

    @classmethod
    def load(
        cls,
        model_path: str,
        system_prompt: str,
        grammar_text: str,
        *,
        model_id: str,
        context_tokens: int,
        max_output_tokens: int,
        threads: int,
    ) -> RouterSession:
        """Open the GGUF, compile the grammar, and prewarm the static prefix.

        The grammar is compiled ONCE here rather than per request, which is only possible
        because the model's output vocabulary is fixed — four modalities, not a profile's
        channel ids. Compiling per request would put a parse of the GBNF on the critical path
        of a function whose whole budget is about a second.

        ``n_batch`` is set to the whole context rather than left at llama.cpp's 512 so the
        prompt prefills in one pass instead of four; prefill dominates a request whose answer
        is a few dozen tokens.

        ``use_mmap`` is left on (the default): the weights are mapped from ``/tmp`` and paged
        in as needed, which keeps peak RSS below the sum of the model and the function's own
        footprint. ``use_mlock`` is off — locking 400 MB of pages resident is the opposite of
        useful when the pages are already on a local filesystem.
        """
        from llama_cpp import Llama, LlamaGrammar  # noqa: PLC0415 — see the class docstring

        started = time.monotonic()
        model = Llama(
            model_path=model_path,
            n_ctx=context_tokens,
            n_batch=context_tokens,
            n_threads=threads,
            use_mlock=False,
            logits_all=False,
            verbose=False,
        )
        grammar = LlamaGrammar.from_string(grammar_text, verbose=False)
        session = cls(
            model=model,
            grammar=grammar,
            system_prompt=system_prompt,
            model_id=model_id,
            max_output_tokens=max_output_tokens,
        )
        logger.info(
            "loaded %s in %.1fs on %d thread(s)", model_id, time.monotonic() - started, threads
        )
        session.prewarm()
        return session

    def prewarm(self) -> None:
        """Evaluate the system turn once so the first real request does not pay for it.

        This is not a cache this module implements. ``llama_cpp.Llama.generate`` compares the
        incoming token ids against the ids it last evaluated and keeps the longest common
        prefix, evaluating only the remainder. Because the system turn is IDENTICAL for every
        request — the router's prompt is fully static, since the per-request part is one line
        of query — that prefix is reused for free. Prewarming moves the one-time prefill into
        cold start, where the caller is already waiting on a container.

        Best effort: a failure here costs latency on the first request, not correctness, and
        refusing to serve over it would turn a slow start into an outage.
        """
        try:
            started = time.monotonic()
            self.model.create_chat_completion(
                messages=[
                    {"role": "system", "content": self.system_prompt},
                    {"role": "user", "content": "[prompt_version=v1] Query: warmup"},
                ],
                max_tokens=1,
                temperature=0.0,
            )
            logger.info("prewarmed the system prefix in %.1fs", time.monotonic() - started)
        except Exception as exc:  # noqa: BLE001 — see the docstring
            logger.warning("prewarm failed (%s); the first request will pay the prefill", exc)

    def answer(self, user_turn: str) -> str:
        """Generate the modality weights, constrained to the compiled grammar.

        ``temperature=0.0`` for greedy decoding, because a sampled router would make an
        ordering irreproducible for no benefit.

        THAT IS NOT THE SAME AS DETERMINISTIC, and the difference was measured rather than
        assumed. Over 6 runs of each of 4 queries in the built container:

        * the **argmax modality never moved** — 6/6 identical winners on every query;
        * two of the four queries returned two distinct weight SETS, differing by exactly one
          0.1 step on a NON-winning modality.

        The cause is float non-associativity in llama.cpp's batched prefill combined with its
        longest-common-prefix cache reuse: a prefix evaluated in one batch shape and reused in
        another does not produce bit-identical logits. Making it exact would mean giving up the
        prefix reuse, which is the single largest latency win available here.

        The consequence is bounded and worth stating plainly rather than hiding: which modality
        dominates is stable, so the mapping's choice of leading channel is stable, but a
        secondary channel's weight can shift by one step between two runs of the same query.
        Anything that assumes a re-run reproduces an ordering byte-for-byte — a result-set cache
        miss, for instance — has to account for that on the caller's side.
        """
        response = self.model.create_chat_completion(
            messages=[
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": user_turn},
            ],
            grammar=self.grammar,
            max_tokens=self.max_output_tokens,
            temperature=0.0,
        )
        return response["choices"][0]["message"]["content"] or ""
