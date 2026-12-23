# Batch Download

The delivery half of Social Reframe. A Bin action starts one run per selected asset; this
pipeline waits until the last of them has finished (`batch-settled-trigger`) and then asks
the downloads service, **as the user who started the action**, for everything those runs
produced with the `proxy/reframe` purpose. One asset gives a direct download; several give
one zip. Either way the job shows on that user's Activity panel and in their notifications,
and the link is minted when they click it.

The run acts within the permission scopes the user held when the action started: the Bin
refuses to start a Social Reframe batch for a user without `assets:download` while this
pipeline is deployed, and the download step is refused again if the scope was revoked
meanwhile. Runs that failed are listed in the batch; the zip holds what succeeded.

It is part of every deployment. The trigger selects batches whose runs **produced a
`proxy/reframe` representation**, whatever pipeline made them — so a face or transcription
Bin action never starts it, and the Bin asks `assets:download` only of a user starting a
pipeline that can produce one. Narrow `source_pipelines` to one pipeline, or change
`produced_purposes` to deliver other kinds of output. The download step sets no `purposes`: each
produced entry downloads its own file at its produced version, so the zip holds every entry the
batch produced, whatever its purpose (a thumbnail or a minted asset too, if the member pipeline
registers one). To zip less, narrow the batch at the trigger: `source_pipelines` and
`produced_purposes`. A `purposes` set there would
beat the entries and zip every matching file of the asset instead. A batch whose runs all failed produced nothing and does not start it.
