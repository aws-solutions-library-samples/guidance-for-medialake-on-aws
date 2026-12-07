# model-serving

`python/model_bundle.py` verifies a staged model bundle at serving startup against the
`bundleDigest` the runtime driver passes (`MEDIALAKE_BUNDLE_DIGEST`): the canonical
`_bundle.json` first, then every file it lists. Serving images copy
it in; it has no dependencies.
