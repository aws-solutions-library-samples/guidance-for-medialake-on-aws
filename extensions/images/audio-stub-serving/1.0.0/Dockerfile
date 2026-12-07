# Stub serving container for the audio-intelligence SageMaker path.
#
# An echo model: implements the standard SageMaker container interface
# (`/ping` + `/invocations` on port 8080) and the audio.model-request.v1
# contract — it reads the request JSON, writes a result.json to the request's
# `output.resultPrefix`, and returns a small acknowledgement. It exists to
# prove the WHOLE invocation path (alias → internal-sagemaker transport →
# async job → ModelJobCompleted → wait-for-async-job resume) and the account's
# SageMaker quotas/wiring, before any real model lands.
#
# Built by CodeBuild (buildspec-pipeline-node-images.yml) with the REPO ROOT
# as the Docker build context. stdlib-only on purpose: a stub with
# dependencies is a stub that can rot.
# REPRODUCIBLE: pinned by digest; boto3 from a hash-verified lock.
FROM public.ecr.aws/docker/library/python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

# CTR-027 and CTR-102: the base is Debian trixie and its pinned digest still ships glibc
# 2.41-12+deb13u4 and zlib1g 1:1.3.dfsg+really1.3.1-1+b1. libc6 and libc-bin are installed at the
# exact 2.41-12+deb13u5 point-release fix and zlib1g at the exact 1:1.3.dfsg+really1.3.1-1+deb13u1
# security fix (DSA-6613-1). Exact pins, not `apt-get upgrade`, keep the image reproducible under
#, and the build fails unless all three are at least those versions.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        libc6=2.41-12+deb13u5 libc-bin=2.41-12+deb13u5 \
        zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc6)" ge '2.41-12+deb13u5' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc-bin)" ge '2.41-12+deb13u5' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge '1:1.3.dfsg+really1.3.1-1+deb13u1' \
    && rm -rf /var/lib/apt/lists/*

# boto3 is the one dependency: the contract's data plane is S3.
COPY extensions/images/audio-stub-serving/1.0.0/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock

COPY extensions/images/audio-stub-serving/1.0.0/src/serve.py /opt/program/serve.py

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
