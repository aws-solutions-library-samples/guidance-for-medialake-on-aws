# Files

- [Deprovision architecture](architecture.md) - The components of the Deprovision service, how the sweeper is triggered, the stores it reads, and code-derived structural facts.
- [Deprovision](overview.md) - The Deprovision service deletes the AWS resources that Media Lake services create at runtime outside CloudFormation, when a deployment is deleted or an operator invokes it.
- [Deprovision resource types](resource-types.md) - The runtime resource types the sweeper deletes, the order it deletes them in, the fields each type requires, and the services that write the registry rows.
