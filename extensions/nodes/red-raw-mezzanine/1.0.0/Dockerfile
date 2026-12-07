# Container image for the red-raw-mezzanine pipeline node, 1.2.0 — AWS Batch GPU tier.
#
# 1.2.0 changes only the handler: the mezzanine representation id is derived from
# the asset (medialake_node_core.rep_identity) and the file is stored under its
# content hash. Everything below is as in 1.1.0.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context. 1.1.0 is IDENTICAL to 1.0.0 in what it contains —
# same handler, same bring-your-own REDline install, same ECS runtime adapter
# as ENTRYPOINT — and differs only in WHERE it runs: the manifest declares
# execution_pattern aws_batch, so the deploy worker registers a Batch job
# definition requesting one GPU instead of a Fargate task definition, and the
# same dispatcher submits it to the GPU job queue.
#
# WHY NO CUDA TOOLKIT IN THE IMAGE
#
# REDline's CUDA plugin (REDCuda-x64.so, installed with the rest of the SDK by
# install-redline.sh) links only libc/libstdc++ (verified with readelf) and
# dlopen()s the NVIDIA DRIVER library (libcuda.so) at run time; RED statically
# links the CUDA runtime it needs. When a Batch job requests a GPU resource, the
# NVIDIA container runtime on the ECS GPU-optimized AMI mounts /dev/nvidia*
# and the driver libraries into the container and sets NVIDIA_VISIBLE_DEVICES.
# The handler sees that (gpu_platform: auto → CUDA, --gpuPlatform 2) and
# REDline finds the driver. An image carrying its own CUDA toolkit would add
# gigabytes and pin a toolkit version against a host driver it does not
# control, for nothing.
#
# It is linux/amd64 (REDline is x86-64 only) and the Batch compute environment
# is x86 GPU instances; the provisioner refuses an arm64 image for this tier.
#
# REDline itself is bring-your-own — see 1.0.0's Dockerfile and the README for
# the licence position and the build_assets mechanism; unchanged here.
#
# Base: the official AWS Lambda Python image. Not because Lambda runs it, but
# because it is AL2023 + Python 3.13 with boto3/botocore preinstalled, the same
# base every other node image uses — only pulled for the amd64 platform here.
# The Lambda RIC entrypoint is overridden below and never runs.
FROM public.ecr.aws/lambda/python:3.13

# REDline is a Qt 5 application (Qt is bundled in the installer) and links
# libX11/libXext/libGL at load time even though it never opens a display; the
# Qt platform is forced offscreen so no X server is ever looked for. The Lambda
# base image is minimal — every package below was found missing by building
# this image against the real installer (each one fails the build or the
# smoke test on its own):
#   libX11 libXext libxcb  — REDline's own NEEDED entries
#   mesa-libGL             — libGL.so.1, NEEDED by the bundled libQt5Gui
#   tar gzip               — the Makeself installer extracts itself with them
#                            (without them it dies with exit 143)
#   glibc-utils            — ldconfig (lives in /sbin here, off sh's PATH)
# /usr/local/lib is NOT on this image's loader path, so it is registered in
# ld.so.conf.d; the R3D SDK also probes it for REDR3D-x64.so. dnf's boolean
# spelling is 0/1, not False.
RUN dnf install -y --setopt=install_weak_deps=0 libX11 libXext libxcb mesa-libGL tar gzip glibc-utils \
    && dnf clean all \
    && rm -rf /var/cache/dnf \
    && echo /usr/local/lib > /etc/ld.so.conf.d/redline.conf
ENV QT_QPA_PLATFORM=offscreen

# 1. Node deps (none beyond the base today; kept for parity + future pins).
COPY extensions/nodes/red-raw-mezzanine/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# 2. The middleware's OWN runtime dependencies (containers cannot attach the
#    shared-utilities layer that supplies these for zip-packaged nodes).
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 3. Shared node middleware (Python), including the ECS runtime adapter.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. REDline — bring-your-own. BUILD_ASSETS_DIR is overridden by the buildspec
#    to the directory it downloaded the customer's installer into; the default
#    is the committed placeholder (README + .keep) so a build with nothing
#    staged still succeeds. REDLINE_INSTALLER_MD5 is optional: when set the
#    installer's embedded Makeself MD5 must match it or the build fails — that
#    is how a deployment pins the exact REDline build it qualified.
ARG BUILD_ASSETS_DIR=extensions/nodes/red-raw-mezzanine/1.0.0/build-assets
ARG REDLINE_INSTALLER_MD5=""
COPY ${BUILD_ASSETS_DIR}/ /opt/red/build-assets/
COPY extensions/nodes/red-raw-mezzanine/1.0.0/install-redline.sh /opt/red/install-redline.sh
RUN REDLINE_INSTALLER_MD5="${REDLINE_INSTALLER_MD5}" sh /opt/red/install-redline.sh /opt/red/build-assets \
    && rm -rf /opt/red/build-assets

# 5. Node handler source.
COPY extensions/nodes/red-raw-mezzanine/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# The Lambda RIC adds LAMBDA_TASK_ROOT to sys.path; plain python does not, so
# pin it explicitly for the adapter's imports (node_middleware + handler).
ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"
# Where install-redline.sh put the binary + R3D SDK libraries, and the marker
# the handler checks before doing any work.
ENV REDLINE_BIN=/usr/local/bin/REDline \
    REDLINE_LIB_DIR=/usr/local/lib \
    REDLINE_INSTALL_STATE=/opt/red/INSTALL_STATE
WORKDIR ${LAMBDA_TASK_ROOT}

# ECS runs the runtime adapter as PID 1 — which is what lets the heartbeat
# thread stop the whole container (REDline included) when the task token dies.
# The adapter resolves the handler from NODE_HANDLER (default handler.handler)
# and the event from NODE_DISPATCH_URI, both provided by the dispatcher.
ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]
