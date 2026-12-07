"""Draft retention sweep worker package.

Sweeps expired ``DRAFT#`` snapshots after their config-driven retention
(counted from the last test run), while never deleting a draft whose
manifest is still referenced by a hot-window execution.

"""
