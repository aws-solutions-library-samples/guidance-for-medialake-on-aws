# Dual-runtime echo (test fixture)

`test-dual-runtime-echo` is a test-only package for the dual-runtime driver gate. It runs the
echo stub on two drivers at once: `sagemaker-async` (`sagemaker-serving-v1#amd64`) and
`lambda-container` (`lambda-runtime-v1#arm64`). Installed as `active-active` in `home`, it shows that
one Version yields one ArtifactSet bundle with two image keys, one catalog row and one
`providerModelId`.

It is never listed in a catalog. Lint gate G21 refuses any reference to a `test-` package outside its
own directory. Install it only for the gate, and uninstall it afterwards.

The Lambda image is arm64 because it reuses the reviewed `audio-stub-lambda` image, which builds
for arm64 only. Two contracts and two image keys are what the gate checks; the architecture is not.
