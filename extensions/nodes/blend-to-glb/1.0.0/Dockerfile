# Container image for the blend-to-glb pipeline node (headless Blender).
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative and
# can include the shared node_middleware Python layer.
#
# Base: Debian slim + awslambdaric — the same "non-AWS base image + Runtime
# Interface Client" pattern as office-to-pdf (the AWS Lambda AL2023 base has no
# Blender packages).
#
# IMPORTANT — single Python only. Debian's Blender links against Debian's
# CPython but resolves ``sys.prefix`` from PATH; on a base image that ships a
# second CPython under /usr/local (e.g. python:3.13-slim), Blender's embedded
# interpreter loads the OTHER stdlib's C extensions and SEGFAULTS the moment
# the glTF exporter imports ctypes. debian:trixie-slim has exactly one Python
# (3.13, the one Blender is built against), so the handler runtime and
# Blender's embedded interpreter share a consistent stdlib.
#
# Licensing note: Blender is GPL-2.0-or-later. It is invoked as a SEPARATE
# SUBPROCESS binary (``blender --background``) — never linked against — so the
# GPL applies to the Blender binary only, exactly like the LibreOffice
# (MPL/GPL-parts) usage in office-to-pdf. Media Lake code in this image remains
# under the project license.
FROM public.ecr.aws/docker/library/debian:trixie-slim

# 1. Headless Blender from the Debian repos (arm64 + x86_64 builds available)
#    + python3-numpy (the bundled glTF exporter imports numpy at export time;
#    --no-install-recommends drops it otherwise) + pip to install the RIC.
#    CTR-027: the pinned debian:trixie-slim digest still ships glibc 2.41-12+deb13u4, so the
#    Debian packages are upgraded at build time and the build fails unless libc6 and libc-bin
#    are at least the 2.41-12+deb13u5 point-release fix.
#    CTR-046: the build also fails unless the four krb5 libraries are at least
#    1.21.3-5+deb13u2, the trixie-security krb5 fix.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        blender \
        python3-numpy \
        python3-pip \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc6)" ge '2.41-12+deb13u5' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc-bin)" ge '2.41-12+deb13u5' \
    && for p in libgssapi-krb5-2 libk5crypto3 libkrb5-3 libkrb5support0; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$p")" ge '1.21.3-5+deb13u2' || exit 1; \
    done \
    && rm -rf /var/lib/apt/lists/*

# 2. Python deps — the Lambda Runtime Interface Client (this base image has no
#    Lambda runtime) and boto3 (the node middleware's only external dep).
#    Installed into Debian's (only) Python; PEP 668 requires the override in
#    a throwaway container image.
COPY extensions/nodes/blend-to-glb/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /tmp/requirements.txt

# 3. Shared node middleware (Python). Container Lambdas cannot attach layers, so
#    the middleware is baked into the image on the task-root import path.
ENV LAMBDA_TASK_ROOT=/var/task
WORKDIR ${LAMBDA_TASK_ROOT}
# The middleware's OWN runtime dependencies. A container cannot attach the
# shared-utilities layer that supplies these for zip-packaged nodes, so without
# this the middleware has its code and none of its deps — and any middleware HTTP
# call (including the subject resolution it now performs for every
# subject-declaring node) fails at runtime with "requests is not installed".
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /tmp/node-middleware-requirements.txt

COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. Node handler source (includes the Blender-side export_glb.py script).
COPY extensions/nodes/blend-to-glb/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# Blender writes its config/cache to HOME — only /tmp is writable in Lambda.
ENV HOME=/tmp
ENV XDG_CONFIG_HOME=/tmp/.config
ENV XDG_CACHE_HOME=/tmp/.cache

# Lambda entry: the RIC bootstraps and calls handler.handler (the
# @node_handler-wrapped entrypoint).
ENTRYPOINT ["python3", "-m", "awslambdaric"]
CMD ["handler.handler"]
