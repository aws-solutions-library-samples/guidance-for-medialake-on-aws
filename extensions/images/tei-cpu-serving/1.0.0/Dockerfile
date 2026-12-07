# Text Embeddings Inference (CPU) for the tei-async profile (runtime-models-huggingface).
#
# BASE IMAGE: AWS's TEI CPU DLC, pinned by DIGEST (tag kept as a label). It is pullable from
# us-east-1 only for these accounts, so building it here into
# modelctl-images is what lets a home or location endpoint in another region run it: the built
# image is replicated like any other.
FROM 683313688378.dkr.ecr.us-east-1.amazonaws.com/tei-cpu:2.0.1-tei1.9.3-cpu-py310-ubuntu24.04@sha256:dace9216b7e8e5f807dbad67acb9c21f045fc16b53480cb56dd2ada75a280dd0

# Two changes from the DLC: an entrypoint that verifies the staged bundle before TEI
# starts and runs TEI on the local directory with the Hub offline (TEI is a Rust binary and
# runs no model code), and a small proxy in front of it on 8080 that times each request, so a
# job can be priced on compute seconds (1.1.0). The proxy needs Python, which the DLC lacks;
# python3-minimal has no json module, so this is the regular package.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
COPY extensions/images/tei-cpu-serving/1.0.0/src/serve.sh /opt/program/serve.sh
COPY extensions/images/tei-cpu-serving/1.0.0/src/proxy.py /opt/program/proxy.py

ENV HF_HUB_OFFLINE=1 \
    MEDIALAKE_MODEL_DIR=/opt/ml/model

ENTRYPOINT ["/bin/bash", "/opt/program/serve.sh"]
