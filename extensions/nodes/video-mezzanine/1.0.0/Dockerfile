# Container image for the video-mezzanine pipeline node (ECS Fargate).
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT as the
# Docker build context, so the COPY paths below are repo-root-relative and include the
# shared node_middleware Python layer. Same shape as audio-proxy: the Lambda Python base
# for its arm64 Python and boto3, the ECS runtime adapter as the entrypoint, and the
# static ffmpeg from imageio-ffmpeg (prores_ks and the FFV1/UT Video/MagicYUV/Snow/ZMBV
# decoders are native ffmpeg codecs, so no external library is needed).
FROM public.ecr.aws/lambda/python:3.13

# 1. Node deps — imageio-ffmpeg bundles a static ffmpeg binary in its
#    manylinux aarch64 wheel; carries the `https` protocol via gnutls.
COPY extensions/nodes/video-mezzanine/1.0.0/src/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# 2. The middleware's OWN runtime dependencies (containers cannot attach the
#    shared-utilities layer that supplies these for zip-packaged nodes).
COPY layers/node-middleware-python/requirements.txt /tmp/node-middleware-requirements.txt
RUN pip install --no-cache-dir -r /tmp/node-middleware-requirements.txt

# 3. Shared node middleware (Python), including the ECS runtime adapter.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# 4. Node handler source.
COPY extensions/nodes/video-mezzanine/1.0.0/src/ ${LAMBDA_TASK_ROOT}/

# The Lambda RIC adds LAMBDA_TASK_ROOT to sys.path; plain python does not, so
# pin it explicitly for the adapter's imports (node_middleware + handler).
ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"
WORKDIR ${LAMBDA_TASK_ROOT}

# ECS runs the runtime adapter as PID 1 — which is what lets the heartbeat
# thread stop the whole container (ffmpeg included) when the task token dies.
# The adapter resolves the handler from NODE_HANDLER (default handler.handler)
# and the event from NODE_DISPATCH_URI, both provided by the dispatcher.
ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]
