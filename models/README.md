# Model artifacts (staging directory)

This directory is where the release pipeline stages **verified** ONNX model artifacts so
they travel inside the release bundle. It is committed with only this file; the binaries
are deliberately **not** in git.

## Why the directory is committed but the binaries are not

Two requirements pull in opposite directions:

- A deployment must never fetch a model from a third party (the model-licensing policy). So
  the bytes have to be *in* the release bundle.
- An 88 MB binary must not be in git history, where it would be paid for on every clone
  forever and could never be removed.

The resolution is that the *directory* is part of the committed tree — so `cdk synth` on
a plain checkout has something to point at and CI's `verify:synth` stays green — while
the *artifacts* are produced at release time by
[`scripts/publish_onnx_models.py`](../scripts/publish_onnx_models.py) and staged here by
the `models:publish` CI job before `.package` builds the bundle.

A plain git checkout therefore has no model here, and that is correct. A **release
bundle** does.

## Layout

```
models/onnx/{model_id}/{version}/model.onnx
models/onnx/{model_id}/{version}/provenance.json
```

The path deliberately mirrors the S3 key the artifact is copied to inside a deployment
(`models/onnx/{model_id}/{version}/model.onnx` under the content bucket), so the
deploy-time copy is a prefix-preserving upload with no translation step. A translation
step is where a version bump silently lands the artifact somewhere nothing reads.

## Adding a model

1. Add an entry to `ONNX_MODELS` in `infra/constants/_services/onnx_models.py` — pinned
   SHA-256, upstream URL, calling convention, and a licence from `ALLOWED_LICENSES`.
2. That is it. The publish job picks it up from the registry; there is no second list.

Both gates are fatal, not advisory: a digest mismatch means the bytes are not the
reviewed bytes, and an undetermined licence means the platform would be redistributing
something nobody signed off. See the script's module docstring for why neither is a
warning.

## Running it locally

```bash
python3 scripts/publish_onnx_models.py --dest models
python3 scripts/publish_onnx_models.py --dest models --check   # verify, fetch nothing
```
