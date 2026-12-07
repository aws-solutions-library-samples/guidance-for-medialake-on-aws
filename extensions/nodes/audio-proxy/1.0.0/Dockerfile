# Container image for the audio-proxy pipeline node, 2.0.0 — ECS Fargate tier.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as
# the Docker build context, so the COPY paths below are repo-root-relative and
# can include the shared node_middleware Python layer.
#
# 2.0.0 moves this node from Lambda to ECS Fargate (execution_pattern
# "ecs_fargate"): the handler is BYTE-IDENTICAL to 1.1.0 — the only change is
# who runs it. Instead of the Lambda Runtime Interface Client invoking
# handler.handler, the ECS runtime adapter (node_middleware.ecs_entrypoint)
# loads the dispatch event from S3, invokes the same @node_handler-wrapped
# function on the main thread, heartbeats Step Functions, and redeems the
# state's task token. That removes Lambda's 15-minute ceiling, which a
# full-length ffmpeg pass over a large source original routinely exceeds.
#
# Base: still the official AWS Lambda Python image — NOT because Lambda runs
# it, but because it is the arm64 Python base every other node image already
# uses and it ships boto3/botocore preinstalled (the middleware's requirements
# file deliberately lists only what this base does not provide). The Lambda
# RIC entrypoint is overridden below and never runs.
FROM public.ecr.aws/lambda/python:3.13

# 1. Node deps — imageio-ffmpeg bundles a static ffmpeg binary in its
#    manylinux aarch64 wheel; carries the `https` protocol via gnutls.
COPY extensions/nodes/audio-proxy/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# 2. The middleware's OWN runtime dependencies (containers cannot attach the
#    shared-utilities layer that supplies these for zip-packaged nodes).
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 3. Shared node middleware (Python), including the ECS runtime adapter.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. Node handler source (identical to 1.1.0).
COPY extensions/nodes/audio-proxy/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# The Lambda RIC adds LAMBDA_TASK_ROOT to sys.path; plain python does not, so
# pin it explicitly for the adapter's imports (node_middleware + handler).
ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"
WORKDIR ${LAMBDA_TASK_ROOT}

# ECS runs the runtime adapter as PID 1 — which is what lets the heartbeat
# thread stop the whole container (ffmpeg included) when the task token dies.
# The adapter resolves the handler from NODE_HANDLER (default handler.handler)
# and the event from NODE_DISPATCH_URI, both provided by the dispatcher.
ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]
