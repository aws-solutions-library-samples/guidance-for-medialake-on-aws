# vLLM text generation for the vllm-async profile (runtime-models-huggingface).
#
# BASE IMAGE: the Hugging Face vLLM DLC (vLLM 0.33.0), pinned by DIGEST. The same digest is
# pullable in us-east-1, eu-west-1 and eu-central-1 (extensions/models/dlc-digests.yaml); building
# it into modelctl-images lets it replicate like any other serving image.
FROM 763104351884.dkr.ecr.us-east-1.amazonaws.com/huggingface-vllm:0.33-gpu-py312-cu130-ubuntu24.04-v1@sha256:5009e0a9f0509c83ca57308909d8c57748450731793f2f54ffb5cb190eca8174

# The only change: an entrypoint that verifies the staged bundle and refuses any Python
# file in it, starts vLLM on the local directory with the Hub offline and without remote code,
# and fronts it on 8080 with a proxy that bounds the request and times the engine.
COPY extensions/images/vllm-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    VLLM_NO_USAGE_STATS=1 \
    DO_NOT_TRACK=1 \
    HF_HOME=/tmp/hf-home \
    PYTHONUNBUFFERED=1 \
    MEDIALAKE_MODEL_DIR=/opt/ml/model

EXPOSE 8080
ENTRYPOINT ["python3", "/opt/program/serve.py"]
