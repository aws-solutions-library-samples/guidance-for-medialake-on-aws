# Capability policy

The capability policy decides which drivers each serving-profile class may run on. It lives in `backend/src/models/runtime/capability_policy.py` and reads only what
`registry.yaml` declares.

How to add a capability value, a requirement, a profile class or a time-limited security
exception, and what CI checks about exceptions, is in
[`extensions/model-runtime-drivers/exceptions/README.md`](exceptions/README.md).
