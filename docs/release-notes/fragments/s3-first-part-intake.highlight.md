### Start processing a video while it is still uploading

The S3 connector can register an asset from the first part of a multipart upload. Create the
connector with `partIngest` and the asset appears as "Uploading" as soon as part 1 lands, and
streaming pipelines can start on it before the upload completes. The same asset becomes
available when the upload finishes, and an aborted upload deletes it.
