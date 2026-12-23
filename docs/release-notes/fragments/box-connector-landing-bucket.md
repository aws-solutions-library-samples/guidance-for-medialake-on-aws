- **connectors:** The Box connector is now version 2.0.0 and version 1.0.0 is removed. A Box
  connector copies into a landing bucket Media Lake makes for it, and its assets belong to the
  Box connector itself instead of an S3 connector; the settings `destinationConnectorId` and
  `destinationPrefix` are gone. A Box connector created on 1.0.0 cannot be moved to 2.0.0:
  delete it and create it again. The assets the old connector made belong to its S3 connector
  and stay there.
- **infra:** Google Cloud Storage and Azure Blob Storage connectors need the deploy setting
  `connectors.outbound_identity_federation: true` in `deploy-config.yaml`. It turns on outbound
  identity federation for the AWS account, which Media Lake does not turn off again. It is off
  by default, and the two connector types cannot sign in to the other cloud without it.
