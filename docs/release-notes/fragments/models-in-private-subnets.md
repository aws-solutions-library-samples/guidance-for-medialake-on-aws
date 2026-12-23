- **infra:** When deploying into an existing VPC that has no free address space for model
  subnets, set `network.existing_vpc.models_use_private_subnets: true` (or
  `ModelsUsePrivateSubnets=true` in `cicd/medialake-advanced.yaml`) to run self-hosted models in
  the private subnets instead. Each private subnet must then be /26 or larger. No model subnets
  and no model-only S3 endpoint are created; models still reach only Amazon S3 over HTTPS, and
  their IAM roles decide which buckets they can read and write. Leave `model_subnet_ids`,
  `model_subnet_cidrs` and `model_subnet_mask` out when this is on. The setting is off by default.
