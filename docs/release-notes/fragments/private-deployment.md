- **infra:** One new setting under `network:` in `deploy-config.yaml`, off by
  default: `private_deployment` (see `infra/deploy-config.example.yaml`). It puts
  the REST API and the web UI behind the VPC together, because neither works
  alone. It needs `mcp_access.enabled: false`, a `domain_name` under a public
  top-level domain, and an ACM `certificate_arn` in the environment's region;
  `allowed_cidrs` lists the networks that may reach the load balancer.
  A private deployment has no WebSocket: notifications and every live screen poll
  instead. The AI assistant works: its runtimes join the VPC, its tools reach the
  API through a VPC Lattice private endpoint, and the browser streams through the
  load balancer. Turning it on in an existing environment moves every function
  that calls the API into the VPC; redeploy pipelines afterwards so their functions
  follow.
