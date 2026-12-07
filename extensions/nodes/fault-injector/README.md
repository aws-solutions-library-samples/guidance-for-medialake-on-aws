# Fault Injector

Permanent test node with a fixed, allowlisted failure repertoire: raise one of the six contract error classes, succeed on attempt N (retry-path testing), sleep-then-timeout, or long-sleep for abort testing. Sleep/timeout durations are capped; every activation is auditable through ordinary config history. deterministic=false — excluded from reuse caching. Ungated in Phase 1 (safety = bounded config + audit + tenant quotas + pipeline authorization).
