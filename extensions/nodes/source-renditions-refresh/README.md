# Source Renditions Refresh

The **TAMS Webhook Pipeline**'s default step. It reads the watched Source with the
connector's read integration (members, flows, timeranges), maps every rendition, picks the
playing one with the rule and writes the snapshot with
`PUT /assets/{id}/source-renditions`. Only a complete read is sent (F-48 / F-53): a read
that failed or hit a limit writes nothing, removes nothing, counts
`SourceRenditionsSkipped{Reason}` and fails the run with the reason. After a complete
snapshot it reports the source's scope (`PUT /connectors/{id}/sources/{ref}/scope`), which
the connector uses to map store notifications and to poll the playing flows.
