- **infra:** The `ConfigOverrides` parameter text now says what it covers and what beats it. It
  reaches every deploy-config block, including `network`, and only an external deploy config in
  S3 wins over it. The Region and account a stack deploys to cannot be set there. JSON only.
