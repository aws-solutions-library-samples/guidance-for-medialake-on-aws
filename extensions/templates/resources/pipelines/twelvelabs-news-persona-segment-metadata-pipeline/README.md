# TwelveLabs News Persona Segment Metadata (Pegasus)

Logs a news video with TwelveLabs Pegasus 1.5 on three timelines — stories, the interviews inside them, and each named speaker's turns — and writes them to the Story, Interview and Speaker lanes.

The Pegasus destination is the `pegasus_model` variable, defaulting to Pegasus 1.5 on Amazon Bedrock (`bedrock/twelvelabs.pegasus-1-5-v1:0`), which needs no API key: Bedrock reads the viewing proxy from S3 in the deployment's Region (under 2 GiB), and outside the US Regions only through its global cross-Region profile, which a tenant administrator must allow on the model policy. Set it to `twelvelabs/pegasus1.5` for the TwelveLabs platform (with the TwelveLabs provider onboarded) and change `persona_producer_label` with it. The three definitions are three billed passes over the video; a two-hour programme takes about six minutes on Bedrock.
