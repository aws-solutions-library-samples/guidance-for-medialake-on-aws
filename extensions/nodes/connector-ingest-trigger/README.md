# Connector Ingest Trigger

Triggers the pipeline when new assets are ingested via a connector. Filter by connector, asset type, or sub-type.

## Ingest events (1.2.0)

**Ingest Events** selects which connector events start a run:

| Event | Fires when |
|---|---|
| Object Ingested (default) | The object is in the catalog and readable. |
| Object Ingest Started | The first part of a multipart upload registered the asset, before the upload completed (S3 GetPart intake, S3 connector 3.8.0 with `partIngest`). The asset's location is `receiving`. |
| Object Ingest Completed | That upload completed; the asset is now readable. |

Select **Started** and **Ingested** together to start one run per object, as early as
possible: a multipart upload starts on Started, anything else on Ingested, and the
Ingested event that completes an already-started upload is skipped. A run started on
Started should pass a **Wait for Ingest** step before any step that reads the whole
object. Only Object Ingested is selected by default, which behaves as 1.1.0.

## Decodable from start (1.2.0)

**Decodable From Start** filters Object Ingest Started on whether the upload can be
decoded from its first part, which the S3 connector reports (an MP4/MOV with its index
before the media, MPEG-TS, Matroska):

| Value | Starts a run |
|---|---|
| Any (default) | regardless, as 1.1.0 |
| Only decodable | only for those uploads (Streaming Video Pipeline) |
| Exclude decodable | for everything else, including events that do not carry the flag (Default Video Pipeline 2.2.0) |

## Run on (1.1.0)

**Run On** (`versions`) is unchanged in 1.2.0: Every version (the default) runs each time
an object is ingested, First version only runs when an object first becomes an asset.
