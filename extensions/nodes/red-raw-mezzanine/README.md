# RED RAW Mezzanine (REDline, GPU)

Decodes a RED `.R3D` camera original into an Apple ProRes mezzanine with a
bring-your-own REDline install, on the **AWS Batch GPU tier**
(`execution_pattern: aws_batch`). The job runs on an EC2 GPU instance and
REDline decodes with its CUDA path (`--gpuPlatform 2`, chosen automatically by
`gpu_platform: auto` when the container can see an NVIDIA device).

Why: REDCODE decode on CPU is slow — measured on 8 vCPU, 8K half-res is 0.42
fps and 6K half-res 0.75 fps, so a 10-minute take is 5–9 hours on CPU.
RED's CUDA decode is an order of magnitude faster on a single T4/A10G/L4.

## What the Batch tier needs

* `batch_gpu.enabled: true` in the deployment's config (off by default). It
  stands up a managed EC2 compute environment (default `g6.2xlarge`,
  `g5.2xlarge`, `g4dn.2xlarge`; scale-from-zero; optional Spot) with a
  `root_volume_gib` (default 500) root disk, plus a job queue. The deploy
  worker then registers a Batch job definition per (pipeline, node) that
  requests one GPU; the same dispatcher Lambda submits it.
* The image is a bring-your-own REDline build (stage the installer, see
  below). No CUDA toolkit is added: REDline's CUDA plugin dlopens the host's
  driver, which the NVIDIA container runtime on the ECS GPU AMI exposes.
* Disk is the instance root volume, not Fargate ephemeral storage, so
  this node's `compute` block has no `ephemeral_gb`; size
  `batch_gpu.root_volume_gib` to the longest clip plus its output instead.

Without the GPU tier enabled the deploy worker refuses this node with a clear
error.

## REDline is bring-your-own (read this first)

REDline is **not** in this repository and **not** in the image this repository
builds by default. RED's *Software License Agreement* (Exhibit A lists
REDLINE) grants the customer a licence to "install and use the RED Software …
for the Customer's business purposes … including the right to integrate the RED
Software into Customer's production pipeline", and.B forbids publishing,
distributing or transferring "the RED Software or any copy thereof" to a third
party. A public Solutions Guidance repository, or an image built from it, would
be exactly that. The full text is at <https://www.reddigitalcinema.com/legal>
("Red Software License Agreement").

So the *deploying customer* obtains REDline and stages it; the build wires it in.

### Enabling RED support in a deployment

1. Download the Linux REDline installer from RED
   (<https://www.red.com/downloads>, a RED account is required and the
   click-through licence is accepted there). This node was developed against
   `REDline_Build_65.0.22_Installer.sh` (R3D SDK 9.1.1). It is a Makeself
   self-extracting archive; do not run it — the image build extracts it.

2. Upload it to an S3 bucket **in the deployment account** under a key prefix of
   `node-build-assets/`. The prefix is load-bearing: the pipeline-node image
   build role is granted `s3:GetObject` on `arn:aws:s3:::*/node-build-assets/*`
   and nothing else, and the buildspec refuses a URI outside it.

   ```bash
   aws s3 cp REDline_Build_65.0.22_Installer.sh \
     s3://<your-bucket>/node-build-assets/redline/REDline_Build_65.0.22_Installer.sh
   ```

3. Publish the URI at the node's build-assets SSM parameter (the path segment
   the build role already reads/writes):

   ```bash
   aws ssm put-parameter --type String --overwrite \
     --name "/<resource_prefix>/<environment>/pipeline-nodes/red-raw-mezzanine/build-assets/redline-installer-uri" \
     --value "s3://<your-bucket>/node-build-assets/redline/REDline_Build_65.0.22_Installer.sh"
   ```

4. Re-run the pipeline-node image build (redeploying `PipelineNodeBuildStack`
   triggers it; or start the `…-pipeline-node-images-x86` CodeBuild project).
   The staged installer participates in the node's source hash, so a new
   installer rebuilds the image; nothing else changes.

5. Import the `red-raw-video-pipeline` template from the catalog. It is
   published but deliberately **not auto-hydrated** — it depends on this
   licence-gated binary.

Without the installer the image still builds (so every other deployment's node
build is unaffected) and the node fails in milliseconds with a
`NodePermanentError` that repeats these instructions.

Optionally pin the exact build: the Dockerfile accepts
`REDLINE_INSTALLER_MD5`, checked against the Makeself header's embedded MD5
(`8e6c4a00f61e469506fb1ea988c32823` for 65.0.22). Add it as a `--build-arg` if
you fork the buildspec.

### What `install-redline.sh` does

Verifies the archive (`--check`), extracts **without** running RED's embedded
post-extract script (which needs root and only copies files), then places
`bin/REDline` in `/usr/local/bin` and `libs/*` (bundled Qt 5, libmpg123, and the
R3D SDK `REDR3D-x64.so`, `REDDecoder-x64.so`, `REDCuda-x64.so`,
`REDOpenCL-x64.so`) in `/usr/local/lib`, runs `ldconfig`, and smoke-tests
`REDline --help`. Verified behaviour that shaped this:

* The R3D SDK probes exactly three places for `REDR3D-x64.so` — the CWD,
  `/usr/local/lib`, and the binary's directory — and ignores
  `LD_LIBRARY_PATH` (strace against 65.0.22). Hence `/usr/local/lib`, and the
  handler runs REDline with CWD = the lib dir as belt-and-braces.
* REDline links `libX11`/`libXext`/`libxcb` (it is a Qt app) even headless;
  the Dockerfile installs them and sets `QT_QPA_PLATFORM=offscreen`.
* `--gpuPlatform` defaults to OpenCL and aborts without a device, so the
  handler always passes `--gpuPlatform` explicitly (see `gpu_platform` below).
* `REDline --help` exits 1 by design; the smoke test keys on the usage text.

## Verified against real clips (REDline 65.0.22, 8 vCPU, CPU-only)

Validated with two RED sample clips (KOMODO-X 6K S35 "Dancer-2", 351 MB, 86
frames, 5760x3240, REDCODE LQ, 24 fps project / 80 fps record, with an `.RMD`;
V-RAPTOR XE 8K VV "Glass Blowing-1", 1.17 GB, 284 frames, 8192x4320, REDCODE ELQ,
23.976 / 47.95 fps, no `.RMD`, no `.RDC` folder). Facts the node now relies on:

* `--printMeta 0` prints ONLY the CSV header row; `--printMeta 2` ONLY the value
  row; `--printMeta 1` prints `Key:<TAB>Value` lines and keys contain colons
  (`Luma Curve: Black X:`). `Lens`/`Aperture`/`Focal Length` appear twice in the
  header (camera block, slate block). The node runs 0 + 2 and zips them, falling
  back to 1. `FPS` is the project rate (the output timeline), `Record FPS` the
  capture rate; `REDCODE` is `LQ`/`MQ`/`HQ`/`ELQ` on current cameras, `5:1` on
  legacy ones.
* **`--res` does not shrink the output.** `--res 2` on the 6K clip exported
  5760x3240 (decoded at half, scaled back up). `--resizeX` alone keeps the source
  height (`--resizeX 2880` → 2880x3240). The node therefore computes the frame
  size (source × decode scale, capped at `max_width`, even numbers) and passes
  `--resizeX` AND `--resizeY`.
* Output is exactly `<outDir>/<--o>.mov`, exit 0 on success; genuine Apple
  ProRes 422 HQ (`apch`, yuv422p10, bt709) plus a `tmcd` timecode track, at the
  project frame rate. The log ends with `Export took N ms` and
  `Export Summary: FPS: x` — surfaced as `encode_seconds` / `encode_fps`.
* Without a GPU REDline logs `No OpenCL devices found` / `No CUDA devices found`
  and proceeds on CPU when `--gpuPlatform 0` is passed.

Measured throughput (frames per second of source, ProRes 422 HQ, 8 vCPU):

| Source | full (`--res 1`) | half (`--res 2`/`3`) | quarter (`--res 4`) |
|---|---|---|---|
| 6K KOMODO-X 5760x3240 | 0.24 | 0.72–0.77 | 7.3 |
| 8K V-RAPTOR XE 8192x4320 | — | 0.42 | 4.9 |

So a 10-minute 24 fps clip (14,400 frames) is roughly 5–9 h at `half` and
35–50 min at `quarter` on 8 vCPU without a GPU. Half-res ProRes 422 HQ output ran
~4.4 MB/frame at 2880x1620 and ~3.8 MB/frame at 4096x2160; quarter ~1.3 MB/frame
at 1440x810 and ~1.1 MB/frame at 2048x1080. These are the numbers behind the
`decode_resolution` guidance below and the case for the GPU tier.

## Configuration (the templatized ProRes spec)

`gpu_platform` (`auto` | `none` | `cuda` | `opencl`): `auto` → CUDA when `NVIDIA_VISIBLE_DEVICES` is set or
`/dev/nvidia0` exists, else CPU. Force `none` to compare CPU decode on a GPU
host.


| Field | Default | REDline | Notes |
|---|---|---|---|
| `prores_profile` | `prores_422_hq` | `--PRcodec 0..5` | 422 Proxy / LT / 422 / 422 HQ / 4444 / 4444 XQ |
| `decode_resolution` | `half` | `--res 1/2/4/8` **+ `--resizeX/Y` = source × scale** | half: 8K → 4K at 0.42 fps; quarter: 8K → 2K at 4.9 fps |
| `max_width` | `0` | caps the computed `--resizeX`, height follows aspect | 0 = no cap |
| `color_science` | `ipp2` | `--colorSciVersion 3/0/2` | IPP2 / camera default / legacy FLUT |
| `apply_camera_look` | `true` | `--useMeta` (+ `--useRMD 1` when an `.RMD` sidecar is staged) | off = flat IPP2 render |
| `include_audio` | `true` | `--noAudio` when false | |
| `decode_threads` | `0` (= vCPUs) | `--decodeThreads N` | |
| `timeout_seconds` | `21600` | Step Functions state timeout | CPU decode is slow; size to the longest clip |
| `heartbeat_seconds` | `600` | heartbeat window | fires only if the task never starts / dies silently |

Sizing (manifest `compute`): **5 vCPU / 10 GiB and one GPU** on the Batch tier
(`vcpu: 5`, `memory_mb: 10240`, `gpu.count: 1`). The whole clip — every
`_NNN.R3D` span — plus the ProRes output must fit on the instance root volume
(`batch_gpu.root_volume_gib`); the handler
checks the budget before staging anything beyond the first segment and fails
with the numbers when it does not fit.

Measured ProRes 422 HQ output: ~3.8 MB/frame at 4096x2160 (≈ 5.5 GB/min at 24
fps), ~1.1 MB/frame at 2048x1080 (≈ 1.6 GB/min). REDCODE itself ran ≈ 4.1 MB/frame on
both samples (8K ELQ and 6K LQ). A 10-minute 8K take at half-res
decode therefore needs ≈ 60 GB source + 55 GB output — comfortably inside the
default 500 GiB root volume; higher REDCODE quality settings or long takes push
toward the edge.

## Inputs and outputs

* Subject: the run's `source/original` (`.R3D`). Sibling `<clip>_NNN.R3D`
  segments and a `<clip>.RMD` look sidecar are discovered in the same S3
  prefix. Config `source_uri` overrides the subject.
* `output.mezzanine` — managed component + `technical` block for
  `representation-register` (`master/mezzanine`).
* `output.red_metadata` — `camera` (normalised: `camera_model`, `sensor`,
  `redcode_ratio`, `iso`, `kelvin`, `tint`, `lens`, `frame_rate`,
  `frame_count`, `start_timecode`, `reel_id`, `clip_name`, …), `raw` (every
  `--printMeta` header verbatim), `redline` (installed build + SDK).
* `output.source_uri` — **the mezzanine**, so a downstream
  `mediaconvert-submit` in upstream mode transcodes it.

## Testing

Unit tests (`tests/`) fake S3 and REDline and run without the binary:

```bash
cd backend && PYTHONPATH=../layers/node-middleware-python/python \
  uv run --extra dev pytest ../extensions/nodes/red-raw-mezzanine/1.0.0/tests -q
```

To exercise the real binary locally (x86-64 Linux), extract the installer with
`--noexec --keep --target ./REDline` and run from its `libs/` directory:

```bash
cd REDline/libs && LD_LIBRARY_PATH=$PWD ../bin/REDline --i /path/A001_C001_0101AB_001.R3D \
  --format 201 --PRcodec 0 --res 2 --gpuPlatform 0 --outDir /tmp/out --o A001_C001_0101AB --useMeta
```

RED publishes sample R3D clips at <https://www.red.com/sample-r3d-files>
(RED account login required; the download is under RED's *Sample R3D File
License Agreement* — internal testing only, so never commit a clip). With a clip
on disk, the opt-in integration test runs the real binary:

```bash
REDLINE_TEST_CLIP=/path/A001_C001_0101AB_001.R3D \
REDLINE_BIN=./REDline/bin/REDline REDLINE_LIB_DIR=./REDline/libs \
uv run --extra dev pytest ../extensions/nodes/red-raw-mezzanine/1.0.0/tests/test_redline_integration.py -q
```
