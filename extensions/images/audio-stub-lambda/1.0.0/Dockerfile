# audio-stub-lambda — the echo stub on the Lambda runtime (lambda-runtime-v1).
#
# REPRODUCIBLE: the base is pinned by digest, and nothing is
# installed: boto3 is part of the Lambda Python runtime.
FROM public.ecr.aws/lambda/python:3.13@sha256:8ea751d7978fa550d12dc170f765b0a9c444cf0c6d51e6b6a98595b7fb9a93be

COPY extensions/images/audio-stub-serving/1.0.0/src/serve.py ${LAMBDA_TASK_ROOT}/serve.py
COPY extensions/images/audio-stub-lambda/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py

RUN python -c "import handler; \
    r = handler.handler({'not': 'a contract'}, None); \
    assert r['status'] == 'rejected', r; print('stub handler loads and rejects a bad request')"

CMD ["handler.handler"]
