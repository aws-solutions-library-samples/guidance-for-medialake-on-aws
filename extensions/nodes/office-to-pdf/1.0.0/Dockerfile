# Container image for the office-to-pdf pipeline node (LibreOffice headless).
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative and
# can include the shared node_middleware Python layer.
#
# Base: Debian slim + awslambdaric. The AWS Lambda AL2023 base has no
# LibreOffice packages, so this node uses the documented "non-AWS base image +
# Runtime Interface Client" pattern instead (the only node that deviates from
# the public.ecr.aws/lambda/python base — everything else about the node
# follows the standard container-node contract).
FROM public.ecr.aws/docker/library/python:3.13-slim

# 1. LibreOffice (writer/calc/impress cores) + fonts for faithful rendering.
#    --no-install-recommends keeps the image lean (no Java, no GUI bits).
#    CTR-054: the base is Debian trixie and its pinned digest still ships zlib1g
#    1:1.3.dfsg+really1.3.1-1+b1, so the Debian packages are upgraded at build time and
#    the build fails unless zlib1g is at least the DSA-6613-1 trixie-security fix.
#    CTR-046: the build also fails unless the four krb5 libraries are at least
#    1.21.3-5+deb13u2, the trixie-security krb5 fix.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer \
        libreoffice-calc \
        libreoffice-impress \
        fonts-dejavu-core \
        fonts-liberation \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge '1:1.3.dfsg+really1.3.1-1+deb13u1' \
    && for p in libgssapi-krb5-2 libk5crypto3 libkrb5-3 libkrb5support0; do \
        dpkg --compare-versions "$(dpkg-query -W -f='${Version}' "$p")" ge '1.21.3-5+deb13u2' || exit 1; \
    done \
    && rm -rf /var/lib/apt/lists/*

# 2. Python deps — the Lambda Runtime Interface Client (this base image has no
#    Lambda runtime) and boto3 (the node middleware's only external dep; the
#    AWS base images ship it, this one does not).
COPY extensions/nodes/office-to-pdf/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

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
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. Node handler source.
COPY extensions/nodes/office-to-pdf/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# LibreOffice writes its profile to HOME — only /tmp is writable in Lambda.
ENV HOME=/tmp

# Lambda entry: the RIC bootstraps and calls handler.handler (the
# @node_handler-wrapped entrypoint).
ENTRYPOINT ["python", "-m", "awslambdaric"]
CMD ["handler.handler"]
