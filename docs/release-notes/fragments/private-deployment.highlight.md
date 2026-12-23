### Private deployments

Media Lake can now run with no part of its API or web app reachable from the
internet. One setting, `network.private_deployment`, makes the REST API a private
API Gateway API that answers only through a VPC endpoint and serves the web app
from S3 behind an internal load balancer instead of CloudFront, with the API,
media and the AI assistant on the same private address. Sign-in, connectors,
pipelines, search, the assistant and video and image playback all work this way.
