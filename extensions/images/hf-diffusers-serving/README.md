# Hugging Face Diffusers Serving

The serving image for the `diffusers-async` profile: Hugging Face Hub image models that a
platform admin installs from the catalog or imports.

- **Runs on** a SageMaker asynchronous endpoint, `linux/amd64`, CUDA (`ml.g6e.xlarge` by
  default). The image is shared by every model on the profile; the weights arrive in the
  staged model bundle at `/opt/ml/model`.
- **Trusts** only the bundle, after checking it against `MEDIALAKE_BUNDLE_DIGEST`. The
  pipeline and component classes in `model_index.json` must be on the allowlist in
  `src/serve.py`, which equals the vetting profile's
  (`scripts/model_runtime/hub_vetting.py`); the Hub is offline and no repository code runs.
- **Serves** `image.diffusers-request.v1` on `POST /invocations`: a prompt, an optional
  `s3://` source image for image-to-image, and size, steps, guidance, seed and image count.
  It writes PNGs and `result.json` (`image.diffusers-result.v1`) under the request's
  `output.resultPrefix` and answers with a small `image.model-ack.v1`.

- **Also serves video** for the `diffusers-video-async` profile (Wan 2.2 TI2V-5B and A14B,
  LTX-2). The pipeline class in `model_index.json` decides which request an endpoint takes:
  `video.diffusers-request.v1` carries a prompt, an optional `s3://` source image and
  width, height, `numFrames` (or `durationSeconds`), `fps`, steps, guidance and seed, all
  capped (at most 129 frames, 1280x720 pixels, 60 steps and a frames x pixels x steps budget).
  The clip is encoded as H.264 (and AAC for LTX-2's audio) with PyAV and written as
  `video.mp4` beside `result.json` (`video.diffusers-result.v1`).

Pinned: the PyTorch 2.6.0 CUDA 12.4 DLC by digest, and `diffusers` 0.42.1 with its
dependencies hash-locked in `requirements.lock`.
