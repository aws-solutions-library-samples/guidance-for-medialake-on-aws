# Pipeline Basics — Learning Pack

Five small, cheap pipelines the user guide walks through — a working example of each
concept the guide teaches, ready to run on an image asset.

**Two passes, and the reason for it.** The package holds the three pipelines that need
nothing from you. The other two each need the id of a pipeline the same import creates,
and a required variable has to be answered when the import is *submitted* — a job parked
on a missing one cannot be resumed with it. So import the package, open the pipeline whose
id you need and copy it from the URL, then import the remaining one on its own with that
id. Chapter 7 of the guide walks it.

| In the package | Imported on its own |
|---|---|
| Learn: First Pipeline · Learn: Chain by Artifact · Learn: Sub-workflow Child | Learn: Chain by Event (needs `source_pipeline_id`) · Learn: Sub-workflow Parent (needs `child_pipeline_id`) |

| Pipeline | Lesson |
|---|---|
| Learn: First Pipeline | triggers, nodes and running a pipeline |
| Learn: Chain by Artifact | connecting pipelines by what they produce |
| Learn: Chain by Event | connecting pipelines by lifecycle event, and required variables |
| Learn: Sub-workflow Child | a reusable child pipeline |
| Learn: Sub-workflow Parent | calling a child and waiting; lineage and failure propagation |

## Cost

None of these transcode, call a model, or talk to an external service. Each run is a
few Lambda invocations.

## Order

Import the pack, then run *Learn: First Pipeline* on an image. Two of the pipelines
ask you for another pipeline's id at import (*Chain by Event*, *Sub-workflow Parent*)
— the guide's chapter 7 explains where to find it.

## Not hydrated on purpose

Most default pipelines appear in a new deployment automatically. These do not: the
import itself is the first lesson (guide chapter 2).
