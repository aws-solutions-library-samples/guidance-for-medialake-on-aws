# SeedVR2 video and image super-resolution for the seedvr-async profile.
#
# SageMaker Async on x86 GPU (`ml.g6e.xlarge` by default, an L40S with 48 GB; `ml.g5.2xlarge`,
# an A10G with 24 GB, is the second pool). SeedVR2 3B is 6.8 GB of fp16 weights (the 7B and 7B sharp 16.5 GB; a 48 GB GPU) plus a
# 0.5 GB video VAE; video activations dominate, so the request caps frames and pixels.
#
# WEIGHTS ARE NOT BAKED IN. The build stages the selected repository files, each checked against
# its SHA-256 in the generated package, into the model bundle; SageMaker mounts it at
# /opt/ml/model, and serve.py verifies it against MEDIALAKE_BUNDLE_DIGEST before loading
# anything.
#
# NOTHING IS DOWNLOADED AND NO REPOSITORY CODE RUNS. The model code is the vendored, hash-listed
# copy of the upstream inference modules in src/seedvr2 (UPSTREAM.json, LICENSE-seedvr2), the
# Hub is offline for the whole process, and no pickle is loaded: the two text embeddings travel
# as tensors inside the DiT .safetensors.
#
# BASE IMAGE: AWS's PyTorch inference DLC, pinned by digest, the one hf-diffusers-serving and
# sam-serving use: torch 2.6.0, CUDA 12.4, Python 3.12, with torchvision.
FROM 763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu-py312-cu124-ubuntu22.04-sagemaker@sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172

COPY extensions/images/seedvr-serving/1.0.0/install-seedvr.sh /tmp/install-seedvr.sh
COPY extensions/images/seedvr-serving/1.0.0/requirements.lock /tmp/requirements.lock
RUN chmod +x /tmp/install-seedvr.sh \
    && DIFFUSERS_VERSION=0.42.1 /tmp/install-seedvr.sh \
    && rm -f /tmp/install-seedvr.sh /tmp/requirements.lock

COPY extensions/images/seedvr-serving/1.0.0/src/seedvr2/ /opt/program/seedvr2/
COPY extensions/images/seedvr-serving/1.0.0/src/seedvr_config.py /opt/program/seedvr_config.py
COPY extensions/images/seedvr-serving/1.0.0/src/seedvr_pipeline.py /opt/program/seedvr_pipeline.py
COPY extensions/images/seedvr-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY extensions/images/seedvr-serving/1.0.0/LICENSE-seedvr2 /opt/program/LICENSE-seedvr2
COPY extensions/images/seedvr-serving/1.0.0/UPSTREAM.json /opt/program/UPSTREAM.json
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

# Set here too, so nothing that runs before serve.py's own settings can reach the Hub.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_DATASETS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HOME=/tmp/hf-home \
    TQDM_DISABLE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
