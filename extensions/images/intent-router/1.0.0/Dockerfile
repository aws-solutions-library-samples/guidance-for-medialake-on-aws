# =============================================================================
# intent-router — llama.cpp serving one small GGUF, no model baked in
# =============================================================================
# Answers "which search channels matter for this query" as a grammar-constrained
# emphasis object. Invoked synchronously by the search route, which multiplies the
# returned weights into RRF in rank space.
#
# NO BASE IMAGE, deliberately. `onnx-runtime-base` exists because several consumers
# would otherwise each re-resolve ONNX Runtime and each copy the thread-sizing fix.
# This image has exactly one consumer, so a base would be a shared layer with
# nothing to share — and it would add an ordering constraint to the manifest for no
# benefit. It also copies none of the node middleware: this is not a pipeline node,
# it is a function the search API invokes directly.
#
# NO MODEL. The GGUF's location and digest come from the package bundle (manifest
# verified against MEDIALAKE_BUNDLE_DIGEST), and the artifact is downloaded to /tmp on
# cold start and verified there. Baking a 498 MB model into
# the image would push it past Lambda's 10 GB image limit far less quickly than it
# would make every re-pin an image rebuild — and the model and the code have genuinely
# different release cadences.
#
# The build context is the REPO ROOT (set by the buildspec), so COPY paths below are
# repo-root-relative.

# =============================================================================
# Stage 1 — compile the llama.cpp wheel. Discarded.
# =============================================================================
# PyPI ships an sdist only for llama-cpp-python, so the wheel has to be built. A
# multi-stage build rather than install-then-remove in one layer, and that is not a
# preference — `dnf remove -y gcc gcc-c++ cmake make git` FAILS on this base image.
# AL2023's Lambda image already ships gcc, cmake, make and git, and other installed
# packages depend on them (`annobin-plugin-gcc` requires gcc, `cmake-data` requires
# cmake, `perl-Git` requires git), so dnf refuses the transaction with a depsolve error
# and the build exits 1 after having already spent two minutes compiling.
#
# A builder stage sidesteps that entirely: the toolchain is never in a layer the final
# image keeps, so nothing has to be un-installed.
# REPRODUCIBLE: both stages are pinned by digest.
FROM public.ecr.aws/lambda/python:3.13@sha256:8ea751d7978fa550d12dc170f765b0a9c444cf0c6d51e6b6a98595b7fb9a93be AS wheelbuilder

# Installed explicitly even though the base happens to ship most of it. Depending on
# what a base image incidentally contains is how a build breaks on a base image bump,
# and this stage is thrown away so there is nothing to be gained by being frugal here.
RUN dnf install -y gcc gcc-c++ cmake make git && dnf clean all

# GGML_NATIVE=OFF is the load-bearing flag. Its default is ON, which makes CMake compile
# with `-march=native` against the BUILD host — and a CodeBuild ARM64 fleet instance is
# not guaranteed to share a microarchitecture with the Lambda fleet. The failure mode is
# not a warning: it is SIGILL on the first inference in production, from an image whose
# build was completely green.
# The build backend comes from a hash-verified lock, and the llama-cpp-python sdist is
# verified against its PyPI SHA-256 (source.lock) before it is compiled; nothing is
# resolved from the index. The built wheel's own hash is then recorded for the final stage.
COPY extensions/images/intent-router/1.0.0/build.lock /tmp/build.lock
COPY extensions/images/intent-router/1.0.0/source.lock /tmp/source.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/build.lock
RUN CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_LTO=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF" \
    pip wheel --no-cache-dir --require-hashes --no-deps --no-build-isolation \
        --no-binary llama-cpp-python --wheel-dir /wheels -r /tmp/source.lock \
    && cd /wheels && printf '%s --hash=sha256:%s\n' "$(ls llama_cpp_python-*.whl)" \
        "$(sha256sum llama_cpp_python-*.whl | cut -d' ' -f1)" > /wheels/local.lock \
    && sed -i 's|^|/wheels/|' /wheels/local.lock && cat /wheels/local.lock

# =============================================================================
# Stage 2 — the runtime image.
# =============================================================================
FROM public.ecr.aws/lambda/python:3.13@sha256:8ea751d7978fa550d12dc170f765b0a9c444cf0c6d51e6b6a98595b7fb9a93be

# -----------------------------------------------------------------------------
# 1. Thread discipline for the OpenMP runtime llama.cpp may link against.
# -----------------------------------------------------------------------------
# Set as image-level env rather than from Python because OpenMP reads these at
# library load, which happens during the first `import llama_cpp` — before any of our
# code could run. Same reasoning, and the same values, as `onnx-runtime-base`.
#
# llama.cpp is told its thread count explicitly (see src/model_loader.py:n_threads,
# sized from the function's memory allocation because the cores visible inside Lambda
# belong to the HOST). Leaving OpenMP to ALSO detect cores gives two independently
# sized pools, and OMP_WAIT_POLICY's default of ACTIVE spins while waiting — which on
# a fractional-vCPU function competes with the work it is waiting for.
ENV OMP_NUM_THREADS=1 \
    OMP_WAIT_POLICY=PASSIVE \
    KMP_BLOCKTIME=0

# -----------------------------------------------------------------------------
# 2. OpenMP's runtime library, then the pre-built wheel.
# -----------------------------------------------------------------------------
# `libgomp` is needed and is easy to miss. It arrives as a dependency of gcc, so the
# builder stage has it implicitly and the runtime stage does not — the compiled
# `libllama.so` links against `libgomp.so.1` and the import fails with
# "cannot open shared object file". That is not a hypothetical: the build-time import
# check below is what caught it, which is the whole reason that check is a RUN and not a
# comment.
#
# The toolchain itself stays out. This is a ~150 KB runtime library, not a compiler.
RUN dnf install -y libgomp && dnf clean all && rm -rf /var/cache/dnf

# `--no-index` so this cannot silently fall back to building from the sdist again if the
# wheel is missing: that would produce a working image with a compiler in it, which is
# exactly what the builder stage exists to prevent, and nothing would report it.
COPY --from=wheelbuilder /wheels /wheels
COPY extensions/images/intent-router/1.0.0/runtime.lock /tmp/runtime.lock
# Runtime dependencies hash-verified from the lock; the binding is the wheel built above,
# installed by the hash the builder recorded, with no index.
RUN pip install --no-cache-dir --require-hashes -r /tmp/runtime.lock \
    && pip install --no-cache-dir --require-hashes --no-deps --no-index -r /wheels/local.lock \
    && rm -rf /wheels /tmp/runtime.lock /root/.cache/pip

# -----------------------------------------------------------------------------
# 3. The handler, the pure routing logic, and the prompt.
# -----------------------------------------------------------------------------
# The prompt is a FILE rather than a string in the source, for two reasons: it is
# edited by people who are not editing Python, and it is the thing a later phase
# overrides from S3 with a version published by the Prompts service. Baked here so the
# image is self-sufficient and so an unreadable override has something to fall back to.
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/intent-router/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py
COPY extensions/images/intent-router/1.0.0/src/model_loader.py ${LAMBDA_TASK_ROOT}/model_loader.py
COPY extensions/images/intent-router/1.0.0/src/routing.py ${LAMBDA_TASK_ROOT}/routing.py
COPY extensions/images/intent-router/1.0.0/src/prompt.md ${LAMBDA_TASK_ROOT}/prompt.md

# -----------------------------------------------------------------------------
# 4. Fail the BUILD, not a cold start, if the native library cannot load.
# -----------------------------------------------------------------------------
# A wheel that compiled but does not import — wrong architecture, a missing shared object, a
# CMake flag that produced an unusable binary — is the most likely way this image breaks, and
# it is completely silent until the first invocation in a deployed account. This check has
# already earned its keep once: it caught `libgomp` being absent from the runtime stage.
#
# The grammar check is here for a reason beyond "it imports": the router's correctness
# argument is that the answer shape cannot be malformed because decoding is constrained.
# `LlamaGrammar.from_string` is what enforces that, and a build of llama.cpp without grammar
# support would still import, still generate, and silently produce free text — which the
# handler would then reject on every single request.
RUN python -c "import llama_cpp; \
    from llama_cpp import Llama, LlamaGrammar; \
    print('llama_cpp', llama_cpp.__version__); \
    g = LlamaGrammar.from_string('root ::= \"a\"', verbose=False); \
    assert g is not None, 'grammar support is absent — constrained decoding would silently not apply'"

# The router's OWN grammar, compiled by the real library. It is a constant (the modality
# vocabulary is fixed by the adapter's training), so a malformed one is malformed for every
# request in every account — which makes a build-time compile the right place to find out.
RUN python -c "import routing; \
    from llama_cpp import LlamaGrammar; \
    LlamaGrammar.from_string(routing.GRAMMAR, verbose=False); \
    assert routing.MODALITIES == ('visual', 'audio', 'transcription', 'metadata'), routing.MODALITIES; \
    print('router grammar compiles over', routing.MODALITIES)"

# The prompt is the text the adapter was DISTILLED against. Its digest is asserted so a
# reword cannot reach a deployed function: the model would still answer, in the right shape,
# worse — with no error anywhere to attribute it to.
RUN python -c "import hashlib, routing; \
    want = 'bfc0640fe0edf5cfa128bf3949f1fc1f5edaed473a0f5f553e04afad3cddc49b'; \
    got = hashlib.sha256(routing.load_prompt_text().encode()).hexdigest(); \
    assert got == want, 'prompt.md has been edited (%s != %s); it is the text the adapter was distilled against' % (got, want); \
    print('prompt digest verified', got)"

# The handler must degrade, not raise, when the model env vars are absent — which they are in
# a build. That is the contract the whole never-fail-the-search design rests on, and this is
# the cheapest place to prove it holds.
RUN python -c "import handler; \
    assert handler._SESSION is None, 'a build has no model; a session here means one was baked in'; \
    r = handler.handler({'query': 'a stormy coastline'}); \
    assert r['degraded'] is True and r['weights'] == {}, r; \
    print('handler degrades without a model instead of raising')"

CMD ["handler.handler"]
