- **infra:** Each environment in `deploy-config.yaml` can now set `bedrock_geography` (`us`, `ca`,
  `eu`, `apac`, `jp`, `au`, `in` or `global`) to choose the Bedrock inference-profile geography.
  Leave it unset to derive the geography from `aws_region`. `global` routes requests worldwide;
  set it only when processing outside the Region's geography is acceptable.
- **agents:** Choose the interface agent's default Claude model with `default_claude_model`
  (`sonnet-5.5`, the default; `sonnet-5`; `opus-5.5`; or `haiku`). The setting is also the
  default model of the seeded interface agent and LangGraph specialist; a choice other than
  `sonnet-5.5` seeds them as `<version>+<profile>` (for example `3.12.0+haiku-5-5`). A bare
  `interface_agent_model_id` such as `anthropic.claude-sonnet-5-5` is now resolved for the
  deployment Region (`us.` in us-west-2, `eu.` in eu-west-1); a prefixed ID such as `eu.…` or
  `global.…` is still used as written. Remove a `us.` pin from an environment outside the US.
- **agents:** Synth now fails when the chosen model has no inference profile in the deployment
  Region's geography, with the message `Bedrock model '<model>' has no inference profile for its
  geography in <region>`. Claude Sonnet 5.5 has none in ap-northeast-1, ap-northeast-2,
  ap-northeast-3, ap-south-1, ap-southeast-1 and sa-east-1. To deploy there, set
  `bedrock_geography: global`, or choose a `default_claude_model` with a local profile (`haiku` or
  `opus-5.5` in ap-northeast-1 and ap-northeast-3, `sonnet-5` in ap-south-1).
- **models:** A Bedrock model pinned to a Region outside the deployment's geography (shipped
  pipeline templates pin us-east-1) now runs from the deployment Region instead. Canada counts as
  its own geography, so in a ca-central-1 deployment Claude Sonnet 5.5 and Haiku 5.5 stay in
  Canada through their `ca.` profile. Claude Sonnet 5 and Opus 5.5 have no Canadian profile and
  still run through `us.` there.
- **agents:** Agents published before this release in an environment outside us-east-1 keep a
  us-east-1 deployment record and cannot be run. Publish each agent again after upgrading.
