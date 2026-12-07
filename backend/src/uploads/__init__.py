"""Upload Lambda handlers for Media Lake.

The ``/uploads`` routes live under ``uploads/api`` and are served by the
consolidated REST API (``infra/stacks/uploads_service_stack.py``). The former
standalone ``handlers/`` package (presigned_url, sign_part, complete, abort)
and its ``UploadSystem`` construct were removed: they predated the
tenant-partitioned session table and no stack instantiated them.
"""
