### Imports turn a pipeline on only when its models are ready

An import now asks for the self-hosted models it needs before it creates anything, and keeps
each pipeline that needs a model off until that model is ready. The job page shows each model
as installing, ready or failed, and which pipelines wait for it. If a model cannot be
installed, or is not ready within an hour, the import fails with the pipeline left off, and
Retry finishes it once the model is fixed. Anyone who can import can install a missing model
that is billed per call; models that run their own instances, and upgrades of an installed
model, still need a platform administrator.
