# Authoring a shared image version

Read [`extensions/README.md`](../README.md) first.

A shared image is a container base or serving image that is not itself a pipeline
node: the ONNX runtime the inference nodes build FROM, the SageMaker serving
containers the audio models run in, the intent-router's llama.cpp image. Nodes
reference one with `build.base_image: "<image_id>@<version>"`; model packages with a
`spec.images[].ref` such as `extensions/images/<image_id>/<version>`
(`extensions/models/*/*/manifest.yaml`). A serving image that loads weights verifies them
against `bundleDigest` with `layers/model-serving/python/model_bundle.py`.

## Files

```
extensions/images/<image_id>/          # e.g. onnx-runtime-base
  README.md
  <version>/                           # bare semver (G5)
    image-manifest.json                # identity, runtime, build
    release.yaml
    Dockerfile, src/, requirements.txt, tests/
```

## `image-manifest.json`

```json
{
  "image_id": "onnx-inference",
  "version": "1.0.0",
  "name": "ONNX Inference",
  "description": "≤ 200 characters — the long prose belongs in README.md",
  "runtime": "python3.13",
  "build": {
    "dockerfile": "Dockerfile",
    "platform": "linux/arm64",
    "base_image": "onnx-runtime-base@1.0.0",
    "base_registries": ["763104351884.dkr.ecr.us-east-1.amazonaws.com"]
  }
}
```

Strict: unknown keys fail G1. Schema: [`docs/api/image-manifest.schema.json`](../../docs/api/image-manifest.schema.json).

- `build.platform` — `linux/arm64` (default) or `linux/amd64`. Each platform is built
  natively by its own CodeBuild project; the amd64 project exists only when some
  image declares amd64 (`PipelineNodeBuildStack._manifest_declares_platform`).
- `build.base_image` — another shared image this one builds FROM (`ARG BASE_IMAGE`).
  It must exist and share the platform; a cross-platform FROM builds green and dies at
  every cold start with an exec-format error, so the derivation refuses it.
- `build.base_registries` — foreign ECR registries the Dockerfile pulls from
  (`docker login` against our own ECR does not authorize an AWS-owned account).

## One source, several platforms: `build.variants`

An image's identity downstream is `image_id` + `version` — the ECR tag
(`<id>-<version>`), the SSM path (`/pipeline-images/<id>/<version>/image-uri`) and
`AudioModel.image_id` carry no platform. So the amd64 build of a source tree is a
*different artifact* from its arm64 build and needs its own id. Declare it once, on
the artifact that owns the source:

```json
"build": {
  "platform": "linux/arm64",
  "variants": [{ "platform": "linux/amd64", "image_id": "audio-stub-serving-x86" }]
}
```

The derivation emits one build per platform. The variant id has no directory of its
own — it is a build identity, not a source tree — and may not collide with any
artifact's id. Do not copy the source tree to give the other platform a directory;
that is the duplication this field exists to remove.

## The build set and its order are derived

`layers/build_config/image_registry.py` walks the version directories, parses each
manifest strictly, and emits the build list **topologically sorted over
`base_image`** — bases first. The buildspec (`buildspec-pipeline-node-images.yml`,
pass 1) runs it and reads the result; the CDK stack runs it at synth to seed the
SSM placeholders and decide whether an amd64 project exists. There is no registry
file to keep in step and no order to maintain by hand. A cycle, an unknown base, a
duplicate id or a missing Dockerfile fails synth and `make lint` (G6), not CodeBuild.

## Walkthrough

Copy the previous version directory, set `version` in `image-manifest.json` to the
new directory name, write `release.yaml` (`change_kind` per the delta — a base image
bump that changes what dependents get is `feature` or `breaking`, never `fix`),
update `README.md`, then `make lint-extensions STRICT=1` and
`bash scripts/ci/layer-tests.sh build-config`.

## External base images are pinned by digest

Every external `FROM` (any reference that is not a build argument, an earlier stage, `scratch`
or already `@sha256:`) must have an entry in `layers/build_config/base-images.lock.json`. The
build pulls that digest, tags it as the reference your Dockerfile names and builds without
`--pull`, so your `FROM public.ecr.aws/...:<tag>` line stays as written. It then fails unless
the built image's first layers are the pinned base's.

- **A new external base:** write the `FROM` line, then run
  `AWS_PROFILE=<profile> python3 scripts/bump-base-images.py` (the profile is needed only for a
  private ECR base such as an AWS Deep Learning Container) and commit the lock change. Never
  edit the lock by hand. `make lint-extensions` gate **G20** fails until the reference is in
  the lock, and fails again if an entry is left that no Dockerfile uses.
- **Refreshing bases:** the same command, in its own reviewed change. Every image whose pinned
  base moved, and every image built on one of those, rebuilds on the next deploy; deployed
  pipelines keep their old image until they are redeployed.
- `python3 scripts/bump-base-images.py --check` reports drift without writing. The
  `base-images:drift` CI job runs it on every pipeline schedule and fails when the lock is
  behind, which is the signal to open a refresh change.
- The check is meant to run on a weekly schedule on `main` (Monday 06:00 UTC, `0 6 * * 1`),
  set up as a scheduled CI job by a maintainer. Without a schedule it runs only when a
  pipeline sets `BASE_IMAGE_DRIFT_CHECK=true`.
- Set the CI/CD variable `BASE_IMAGE_DRIFT_ROLE` to a role that can call only
  `ecr:GetAuthorizationToken`, `ecr:BatchGetImage` and `ecr:DescribeImages` on the base-image
  registries, and the job vendors it instead of `DEFAULT_AWS_IAM_ROLE`. Unset, the job uses
  the global role.

Consumers pin `<id>@<version>` explicitly, so a new image version ships nothing until
a node manifest's `build.base_image` or an `AudioModel` points at it.
