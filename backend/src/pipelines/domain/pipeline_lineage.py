"""A pipeline's lineage: what stays the same when the pipeline is installed again.

A pipeline id names one deployed incarnation. It is minted when the pipeline is
created and is never reused, which is what lets a run be tied to the exact
definition, state machine and versions that ran.

It is the wrong thing to group runs by. A pipeline the templates service installs
(every default pipeline) is created again whenever it is found missing, and the new
incarnation has a new id and the old name. Grouped by id, the runs of what a reader
calls "the Default Video Pipeline" split into one group per incarnation.

The lineage id is the same for every incarnation:

* a pipeline installed from a template: the template it was installed from. The
  templates service is the only caller that records one, and it installs a template
  resource at most once per tenant;
* any other pipeline: its own id. A hand-made pipeline that is deleted and made
  again is a different pipeline.

It is recorded on each run when the run is first seen, so it outlives the pipeline.
"""

from __future__ import annotations

#: Marks a lineage that is a template rather than a pipeline id. A pipeline id is a
#: UUID or a ULID and holds no colon, so the two cannot collide.
TEMPLATE_LINEAGE_PREFIX = "template:"


def pipeline_lineage_id(pipeline_id: str, source_template_id: str | None) -> str:
    """The lineage id of a pipeline. See the module docstring."""
    if source_template_id:
        return f"{TEMPLATE_LINEAGE_PREFIX}{source_template_id}"
    return pipeline_id
