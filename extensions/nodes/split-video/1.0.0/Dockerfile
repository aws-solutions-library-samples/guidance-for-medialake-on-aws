# Container image for the split-video pipeline node (Lambda, container packaging).
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as the
# Docker build context, so COPY paths are repo-root-relative. Same shape as
# audio-normalize 1.1.1: imageio-ffmpeg supplies a static ffmpeg, and the shared node
# middleware is copied in because a container cannot attach the layer.
FROM public.ecr.aws/lambda/python:3.13

COPY extensions/nodes/split-video/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

COPY extensions/nodes/split-video/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

CMD ["handler.handler"]
