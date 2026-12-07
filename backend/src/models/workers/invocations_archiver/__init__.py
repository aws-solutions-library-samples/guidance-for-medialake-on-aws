"""Cold-tier archiver for model invocations.

Python inside an otherwise-TypeScript domain, following the precedent set by
``models_search_indexer``: the cold-store and contract machinery
(``shared_utilities.cold_store``, ``shared_utilities.invocation``) lives in the
shared Python layer, and reimplementing the validated Athena MERGE in TypeScript
would mean maintaining two copies of the money-and-history write path.
"""
