- **fix:** Service-to-service calls that set their own caller proof (model price
  lookups, the agents API's prompt and team lookups) were signed with two proof
  headers and sent with one, and the entity service signed a bare comma in a query
  string. A private API verifies the signature and refused both with 403, which left
  models unpriced (every chat run stopped for a cost approval) and asset link
  snapshots unread. The signer now keeps exactly one of each proof, and the comma is
  encoded.
