# Reference Rust ECS Fargate node image.
#
# Built by buildspec-pipeline-node-images.yml with the REPO ROOT as the Docker
# context (so the path-dependency on layers/node-middleware-rust resolves), and
# natively per architecture (arm64 default, amd64 in the sibling project) — NOT
# via QEMU. The AWS SDK links aws-lc-rs (C crypto), so a native build is the
# reliable path.
#
# Multi-stage: compile in the Rust image, ship only the bootstrap binary on the
# OS-only provided.al2023 base. The container ENTRYPOINT is the ECS adapter.

FROM public.ecr.aws/docker/library/rust:1-bookworm AS builder
WORKDIR /build
# Copy the whole repo (context is repo root) so the path dependency on the
# middleware crate resolves. .dockerignore trims build outputs.
COPY . .
WORKDIR /build/extensions/nodes/echo-ecs-rs/1.0.0
RUN cargo build --release && \
    cp target/release/echo-ecs-rs /bootstrap

FROM public.ecr.aws/lambda/provided:al2023
# The ECS task runs this as its container command; it is also a valid Lambda
# bootstrap, so the same image works for the (rare) container-Lambda case.
COPY --from=builder /bootstrap ${LAMBDA_RUNTIME_DIR}/bootstrap
ENTRYPOINT ["/var/runtime/bootstrap"]
