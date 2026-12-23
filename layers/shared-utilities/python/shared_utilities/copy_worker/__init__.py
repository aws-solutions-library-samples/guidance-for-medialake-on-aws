"""The parts of a copying worker for an object store that no one provider owns.

A connector for a bucket or container in another cloud copies each object into the landing
bucket Media Lake makes for it and keeps the copy in step. Everything such a worker needs
apart from "how to ask this one store" lives here, so a provider's package is a thin adapter:

* :mod:`.store`: the :class:`~.store.ObjectStore` protocol a provider implements;
* :mod:`.state`: the worker's rows in the connector's own partition;
* :mod:`.decide` and :mod:`.objects`: the one rule for what to do about an object;
* :mod:`.listing` and :mod:`.syncjob`: the resumable listing (``count`` and ``copy``) and
  the sync reports;
* :mod:`.copy_run` and :mod:`.report_run`: the copy function and the report function;
* :mod:`.hints`: a provider's event is a hint to look, never data to trust;
* :mod:`.cleanup`, :mod:`.stats`, :mod:`.setup_check`: the worker's other actions;
* :mod:`.worker`: the control worker that ties them together;
* :mod:`.platform_api`: the signed calls to the platform API.

Nothing here names a provider: a provider is a value (its ``source_system`` tag), never
a branch.
"""
