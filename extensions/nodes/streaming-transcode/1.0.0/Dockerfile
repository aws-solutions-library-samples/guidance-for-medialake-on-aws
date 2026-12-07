# Container image for the streaming-transcode pipeline node, 1.0.0 — ECS Fargate tier.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as the
# Docker build context, so COPY paths are repo-root-relative and can include the shared
# node_middleware Python layer. Same layout as audio-proxy 2.0.0.
#
# The step runs for the life of a multipart upload, which is why it is a Fargate task:
# Lambda stops at 15 minutes. The ECS runtime adapter (node_middleware.ecs_entrypoint)
# loads the dispatch event from S3, runs the @node_handler function, heartbeats Step
# Functions and redeems the task token.
FROM public.ecr.aws/lambda/python:3.13

# 1. Node deps: imageio-ffmpeg bundles a static ffmpeg (libx264, tee and segment muxers).
#    requirements.txt also pins boto3/botocore 1.44.15, the first public release with
#    S3 GetPart; the base image's boto3 is older and has no s3.get_part.
COPY extensions/nodes/streaming-transcode/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# 2. The middleware's own runtime dependencies.
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 3. Shared node middleware (Python), including the ECS runtime adapter.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. Node source.
COPY extensions/nodes/streaming-transcode/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"
WORKDIR ${LAMBDA_TASK_ROOT}

ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]
