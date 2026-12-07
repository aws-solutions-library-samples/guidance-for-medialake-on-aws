### Media Lake 2.0, first public beta

Media Lake 2.0 is a complete rewrite of Media Lake 1.x: a multi-tenant, event-driven media asset
platform that deploys into your own account as one AWS CDK app. It is a new deployment, not an
upgrade of 1.x.

- **Ingest and storage.** Connect S3 buckets and bring in what is already there; asset versions
  are kept; files move between storage tiers.
- **Pipelines.** Build pipelines on a visual canvas or with the assistant, from more than 150
  nodes and a template catalog, and run media through them as it arrives.
- **Search.** Find assets, the people and things in them, and where people appear together.
- **Entities.** People, organisations and other names are created once, resolved across
  programmes, checked against the web, and kept with their provenance and history.
- **Review and editing.** Reviews, crop plans and social reframing, frame stepping on video, and
  a video editor.
- **Models.** Install self-hosted models after deployment, including from Hugging Face, for
  transcription, diarization and more.
- **Agents.** An assistant on every page, agents on Strands or LangGraph with the tools, MCP
  servers and skills you manage, and Media Lake from Claude and Amazon Quick.

Every pipeline node, template, model and connector starts at version 1.0.0.
