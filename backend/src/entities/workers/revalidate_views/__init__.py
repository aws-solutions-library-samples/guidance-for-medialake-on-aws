"""revalidate_views — the drift plane.

Two entry points over one shared core:

* ``handler.handler`` — the SQS consumer (schema + workflow lifecycle events);
* ``sweep.handler`` — the scheduled reconciliation backstop;
* ``revalidate.revalidate_view`` — the check both of them run.
"""
