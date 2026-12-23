# Participants

Who takes part in an interview or story.

The edge carries `confidence`, `note` and `role`. `role` is free text: the role the
participant is given in the source, such as a job title ("Managing director") or a part in
the programme ("Host"). It is the same catalog field the organization links use. Pipelines
write it from the extracted participant's `role`, and write nothing when the extraction found
none. Version 2.0.0 replaced the earlier `participantRole` enum with it.
