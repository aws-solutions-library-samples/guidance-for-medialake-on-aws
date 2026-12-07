# Files

- [Uploads API](api.md) - Every HTTP route of the Uploads service, with its inputs, response and a request example, generated from the route handlers.
- [Uploads architecture](architecture.md) - The components of the Uploads service, what triggers each function, the stores it uses, and code-derived structural facts.
- [Uploads events](events.md) - The event the Uploads service publishes, the event it consumes to link an asset to an upload session, and how both are delivered.
- [Uploads](overview.md) - The Uploads service issues presigned upload URLs, tracks each upload as a session, controls who may upload to which target, and links a landed object back to the asset it became.
- [Upload sessions and presigning](sessions.md) - How an upload is validated, presigned, tracked as a session, completed, registered as an asset and aborted, and which contexts decide where the bytes land.
- [Upload targets, access and locations](targets.md) - How an upload is addressed to a connector or an alias, how the target's access mode and grants decide who may upload, and how recent and favorite locations are kept.
