### Deploy into an existing VPC

Media Lake can now be deployed into a VPC you already have. Name the VPC and 2 or 3 private
subnets in `network.existing_vpc` (or the Advanced Networking parameters of
`cicd/medialake-advanced.yaml`); add your own isolated model subnets or let Media Lake create
them, and choose which VPC endpoints it creates. Before anything is created the deploy checks
the subnets, their internet egress (NAT gateway, Transit Gateway, Cloud WAN, firewall) and any
endpoints already in the VPC, and fails within minutes with the reason. Cleanup never deletes
your VPC or anything in it Media Lake did not create.

`make validate-config` runs the same checks, and the rest of the config's account checks
(bootstrap, quotas, certificates, keys), before you deploy; `make network-discover` finds the ids.
