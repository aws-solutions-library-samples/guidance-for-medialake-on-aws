# Media Lake interface agent — AgentCore Runtime container.
#
# AgentCore Runtime requires an ARM64 image that exposes an HTTP server on
# port 8080 implementing GET /ping and POST /invocations.
# https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-service-contract.html
FROM --platform=linux/arm64 public.ecr.aws/docker/library/python:3.13-slim

# CTR-054: python:3.13-slim is Debian trixie, and the pinned digest still ships zlib1g
# 1:1.3.dfsg+really1.3.1-1+b1. Upgrade the Debian packages at build time and fail the build
# unless zlib1g is at least the trixie-security fix from DSA-6613-1.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge '1:1.3.dfsg+really1.3.1-1+deb13u1'

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    AGENT_OBSERVABILITY_ENABLED=true \
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false \
    POWERTOOLS_METRICS_NAMESPACE=MediaLake/Agents

WORKDIR /app

COPY requirements.txt requirements-otel.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt -r /app/requirements-otel.txt

# aws-opentelemetry-distro without its dependencies: every ADOT release pins
# opentelemetry-api==1.44.0 (GHSA-xcq7-p3pf-p88h), so its OpenTelemetry line is
# installed above at 1.45.2 / 0.66b2 instead. See requirements-otel.txt.
RUN pip install --no-cache-dir --no-deps aws-opentelemetry-distro==0.21.0

COPY src/ /app/

EXPOSE 8080

# Run as a non-root user for least privilege.
RUN useradd --create-home --uid 1000 agent && chown -R agent:agent /app
USER agent

# ADOT's auto-instrumentation: one root span per turn under the browser's
# traceparent. GenAI content capture is off.
CMD ["opentelemetry-instrument", "python", "-u", "server.py"]
