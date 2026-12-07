# Files

- [Assets API](api.md) - Every HTTP route of the Assets service, with its inputs, response and a request example, generated from the route handlers.
- [Assets architecture](architecture.md) - The components of the Assets service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Assets data model](data-model.md) - The records the Assets service stores, their keys and relationships, and where each record lives.
- [Assets delivery](delivery.md) - How a caller turns an asset into bytes it can use, through resolution, previews, thumbnails, share links and player links.
- [Assets downloads](downloads.md) - How a selection of assets, files and segments becomes a download, including restores from archive storage, zip assembly, clips and notifications.
- [Assets events](events.md) - The events the Assets service publishes and consumes, how they are delivered, and generated examples.
- [Assets ingest and registration](ingest.md) - How an object becomes an asset, how a repeat or a duplicate is decided, and how storage roots bound what a registration may name.
- [Assets lifecycle](lifecycle.md) - The four lifecycle states of an asset, the commands that move it between them, holds, purge, and which writes each state allows.
- [Assets metadata](metadata.md) - How an asset's metadata is stored in versioned namespaces, who may write it, how a write reaches production, and the limits that apply.
- [Assets](overview.md) - The Assets service records what media exists, every copy of it, its metadata and segments, and how to deliver it.
- [Assets segments, marker bars and comments](segments.md) - How timed and spatial segments are stored in versioned lanes, how a lane reaches production, review holds, crop plans, marker bars and comment threads.
- [Assets storage tiering](storage.md) - How the Assets service classifies where a file's bytes sit, moves them to another storage class, retrieves offline bytes, and reports completion.
- [Assets representation versions](versions.md) - How representation versions are created, ordered, retained and restored, and how a derivative records the source version it was made from.
