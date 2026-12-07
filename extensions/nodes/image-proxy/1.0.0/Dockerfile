# Container image for the image-proxy pipeline node.
#
# Bundles four decode backends: libvips (via pyvips), LibRaw (via rawpy), OpenEXR
# and Pillow (+ JPEG XL plugin). See src/requirements.txt for why each is needed —
# the pyvips-binary libvips is deliberately lean and cannot read EXR, JPEG XL,
# JPEG 2000, Radiance, Netpbm or anything that would need ImageMagick.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative and
# can include the shared node_middleware Python layer.
#
# Base: the official AWS Lambda Python 3.13 image (arm64 via --platform).
FROM public.ecr.aws/lambda/python:3.13

# 1. Python deps — every native library arrives as a prebuilt manylinux aarch64
#    wheel, so there is no dnf/apt install and no compilation step.
COPY extensions/nodes/image-proxy/1.0.0/src/requirements.txt /tmp/requirements.txt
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

# 3. Node handler source (handler.py plus the sibling decode modules).
COPY extensions/nodes/image-proxy/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# Lambda calls handler.handler (the @node_handler-wrapped entrypoint).
CMD ["handler.handler"]
