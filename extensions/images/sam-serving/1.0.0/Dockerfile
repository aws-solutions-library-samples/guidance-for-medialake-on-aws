# Meta Segment Anything (SAM 2 and SAM 3) image segmentation for the sam-async profile.
#
# SageMaker Async on x86 GPU (`ml.g5.xlarge` by default, one A10G with 24 GB). SAM 2.1 large is
# 0.9 GB of float32 weights and SAM 3 3.4 GB; both need CUDA to answer in seconds.
#
# WEIGHTS ARE NOT BAKED IN. The build stages the selected repository files, each checked against
# its SHA-256 in the generated package, into the model bundle; SageMaker mounts it at
# /opt/ml/model, and serve.py verifies it against MEDIALAKE_BUNDLE_DIGEST before loading
# anything.
#
# NOTHING FROM THE REPOSITORY RUNS. The Hub is offline for the whole process, the model class
# is transformers' own Sam2Model or Sam3Model (never AutoModel or remote code), and the model
# directory may hold no Python or pickle files. Meta's own `sam2` and `sam3` packages are not
# installed.
#
# BASE IMAGE: AWS's PyTorch inference DLC, pinned by digest, the one hf-diffusers-serving uses:
# torch 2.6.0, CUDA 12.4, Python 3.12, with torchvision (the SAM image processors need it).
FROM 763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu-py312-cu124-ubuntu22.04-sagemaker@sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172

COPY extensions/images/sam-serving/1.0.0/install-sam.sh /tmp/install-sam.sh
COPY extensions/images/sam-serving/1.0.0/requirements.lock /tmp/requirements.lock
RUN chmod +x /tmp/install-sam.sh \
    && TRANSFORMERS_VERSION=5.22.2 /tmp/install-sam.sh \
    && rm -f /tmp/install-sam.sh /tmp/requirements.lock

COPY extensions/images/sam-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

# Set here too, so nothing that runs before serve.py's own settings can reach the Hub.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_DATASETS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HOME=/tmp/hf-home \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
