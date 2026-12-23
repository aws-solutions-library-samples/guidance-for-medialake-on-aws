# Container image for the audio-normalize-fargate pipeline node — ECS Fargate tier.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative and
# can include the shared node_middleware Python layer.
#
# This node runs audio-normalize's handler on ECS Fargate (execution_pattern
# "ecs_fargate"), the same move audio-proxy made in its 2.0.0. It holds no
# source of its own: both COPY lines below take audio-normalize/1.0.0/src/, so
# one handler serves both nodes (gate G28 refuses a second copy) and only who
# runs it changes. The image buildspec hashes that copied tree too, so a fix
# to the handler rebuilds this image. Instead of the Lambda
# Runtime Interface Client invoking handler.handler, the ECS runtime adapter
# (node_middleware.ecs_entrypoint) loads the dispatch event from S3, invokes the
# same @node_handler-wrapped function, heartbeats Step Functions and redeems the
# state's task token. That removes Lambda's 15-minute ceiling: the Analysis
# Audio Pipeline decodes every new asset's original, and a streamed read of a
# large original does not fit in it.
#
# Base: still the official AWS Lambda Python image — not because Lambda runs it,
# but because it is the arm64 Python base every other node image uses and it
# ships boto3/botocore preinstalled. The Lambda RIC entrypoint is overridden
# below and never runs.
FROM public.ecr.aws/lambda/python:3.13

# 1. Python deps — imageio-ffmpeg bundles a static ffmpeg binary in its
#    manylinux aarch64 wheel, so no dnf/apt install of ffmpeg is required.
#    The bundled build carries the `http` protocol the loopback range proxy
#    read requires (same streaming approach as audio-proxy).
COPY extensions/nodes/audio-normalize/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# 2. The node middleware's OWN dependencies (containers cannot attach the
#    shared-utilities layer that supplies these for zip-packaged nodes).
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 3. Shared node middleware (Python), including the ECS runtime adapter.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. Node handler source: audio-normalize's, the one source both nodes run.
COPY extensions/nodes/audio-normalize/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# The Lambda RIC adds LAMBDA_TASK_ROOT to sys.path; plain python does not, so
# pin it explicitly for the adapter's imports (node_middleware + handler).
ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"
WORKDIR ${LAMBDA_TASK_ROOT}

# ECS runs the runtime adapter as PID 1 — which is what lets the heartbeat
# thread stop the whole container (ffmpeg included) when the task token dies.
# The adapter resolves the handler from NODE_HANDLER (default handler.handler)
# and the event from NODE_DISPATCH_URI, both provided by the dispatcher.
ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]
