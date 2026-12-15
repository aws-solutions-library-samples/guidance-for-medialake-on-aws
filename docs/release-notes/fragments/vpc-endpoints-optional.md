- **infra:** `network.endpoints` can now turn on 32 additional interface VPC endpoints, one for
  each other AWS service that workloads in the private subnets call: SQS, KMS, STS, Step
  Functions, Lambda, Bedrock, Bedrock AgentCore, Athena, Glue, S3 Tables, S3 Vectors, Scheduler,
  SSM, Amazon Location, Rekognition, CloudWatch, SageMaker runtime, CloudFormation, resource
  tagging, Cost Explorer, ECR and ECS. They are off by default, so an existing deployment is
  unchanged. Set `network.endpoints: all` for every one, `{all: true, <name>: false}` for all
  but some, or `{<name>: true}` for only those. It works in a Media Lake-created VPC and in an
  existing one. An endpoint the Region does not offer is skipped with a warning at synth, and
  each endpoint is placed only in the private subnets whose availability zone offers it. AWS
  bills each interface endpoint per zone per hour. Private DNS is VPC-wide, so in a shared VPC
  turn on only the endpoints no other workload uses. The pipeline templates take the same
  choice in `AdditionalVpcEndpoints` and `AdditionalVpcEndpointList`. Internet egress is still
  required for the shared REST API and third-party APIs.
