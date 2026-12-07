# Container image for the extract-lower-third-frames pipeline node (ffmpeg via imageio-ffmpeg).
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative and
# can include the shared node_middleware Python layer.
#
# Base: the official AWS Lambda Python 3.13 image (arm64 via --platform).
FROM public.ecr.aws/lambda/python:3.13

# 1. Python deps — imageio-ffmpeg bundles a static ffmpeg binary in its
#    manylinux aarch64 wheel, so no dnf/apt install of ffmpeg is required
#    (same pip-only approach as audio-proxy).
COPY extensions/nodes/extract-lower-third-frames/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The middleware's OWN runtime dependencies. A container cannot attach the
# shared-utilities layer that supplies these for zip-packaged nodes, so without
# this the middleware has its code and none of its deps — and any middleware HTTP
# call (including the subject resolution it now performs for every
# subject-declaring node) fails at runtime with "requests is not installed".
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 2. Shared node middleware (Python). Container Lambdas cannot attach layers, so
#    the middleware is baked into the image on the task-root import path.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 3. Node handler source.
#
# THIS VERSION'S source, and the path is the whole point. 1.1.0's Dockerfile is
# byte-identical to 1.0.0's and copies `1.0.0/src/`, so 1.1.0's image carried
# 1.0.0's handler and its declared version was unverifiable from the outside:
# Docker built one image from identical context, and ECR tagged the same digest
# `...-1.0.0`, `...-1.1.0` and `...-1.2.0`. The consequence was silent and
# expensive — 1.1.0's whole reason for existing is `concurrency`, which 1.0.0's
# handler does not read, so every pipeline that set it ran serially while the
# platform reported the node as 1.1.0. Verified forensically from the emitted
# logs: `location: handler:557` matches 1.0.0's call site, not 1.1.0's 612.
COPY extensions/nodes/extract-lower-third-frames/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# Lambda calls handler.handler (the @node_handler-wrapped entrypoint).
CMD ["handler.handler"]
