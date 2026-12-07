# Container image for the image-metadata pipeline node.
#
# Bundles libvips (via pyvips), OpenEXR and Pillow (+ JPEG XL plugin). See
# src/requirements.txt for why the latter two are required — the pyvips-binary
# libvips cannot open EXR, JPEG XL, JPEG 2000, Radiance, Netpbm or anything that
# would need ImageMagick, and this node runs first in the image pipeline.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative.
FROM public.ecr.aws/lambda/python:3.13

# 1. Python deps — all prebuilt manylinux aarch64 wheels, no dnf/apt needed.
COPY extensions/nodes/image-metadata/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The middleware's OWN runtime dependencies. A container cannot attach the
# shared-utilities layer that supplies these for zip-packaged nodes, so without
# this the middleware has its code and none of its deps — and any middleware HTTP
# call (including the subject resolution it now performs for every
# subject-declaring node) fails at runtime with "requests is not installed".
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 2. Shared node middleware (Python) baked into the image (containers can't
#    attach layers).
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 3. Node handler source (handler.py plus the format_metadata sibling module).
COPY extensions/nodes/image-metadata/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

CMD ["handler.handler"]
