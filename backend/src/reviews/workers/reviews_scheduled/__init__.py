"""reviews-scheduled worker — sole EventBridge Scheduler target.

Handles per-review timeout and SLA-breach fires (discriminated by payload
``kind``), treating the schedule payload as untrusted input.
"""
