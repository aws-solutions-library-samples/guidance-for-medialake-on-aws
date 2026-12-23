# Validate this template

No Azure tool validated `template.json` when this folder was written: the Azure CLI was not
installed on the build host. The file was written against Microsoft's template reference pages
(cited in each resource's `comments`) and is checked only by `test_template_invariants.py`
(`python3 -m unittest` in this folder). Run the steps below once before the first release,
against a test subscription with a test storage account and container you can lose track of.

Needs Azure CLI 2.60 or newer (`az version`) and, on the test resource group, the rights listed
in `README.md`.

## 1. Test values

Use your own test values. The short id is 8 lowercase hex. The key is any 32 or more characters
(for a test only; Media Lake mints the real one).

```
RG=YOUR_TEST_RESOURCE_GROUP          # the storage account's resource group
SA=yourteststorageacct
CONTAINER=your-test-container
ENDPOINT=https://YOUR_MEDIA_LAKE_DEV_ENDPOINT   # a live Media Lake dev connector's event address
ISSUER=https://YOUR_AWS_OUTBOUND_ISSUER          # from the dev deployment's OUTBOUND_OIDC_ISSUER_URL
ROLE_ARN=arn:aws:iam::YOUR_ACCOUNT:role/YOUR_CONNECTOR_ROLE
SHORT=0123abcd
read -rs EVENT_KEY                                # paste the key; it is not echoed or kept in history
```

## 2. Validate and what-if

From this folder:

```
az deployment group validate --resource-group "$RG" --template-file template.json \
  --parameters awsIssuerUrl="$ISSUER" awsRoleArn="$ROLE_ARN" endpointUrl="$ENDPOINT" \
               storageAccountName="$SA" containerName="$CONTAINER" connectorShortId="$SHORT" \
               eventKey="$EVENT_KEY"

az deployment group what-if --resource-group "$RG" --template-file template.json \
  --parameters awsIssuerUrl="$ISSUER" awsRoleArn="$ROLE_ARN" endpointUrl="$ENDPOINT" \
               storageAccountName="$SA" containerName="$CONTAINER" connectorShortId="$SHORT" \
               eventKey="$EVENT_KEY"
```

`eventKey` on the command line is visible in the shell's process list while the command runs.
Use a test key only, or pass the parameters from a parameters file in a private folder
(`--parameters @/path/params.json`, file mode 600) and delete it afterwards.

Check on the what-if:
- Create: `Microsoft.ManagedIdentity/userAssignedIdentities` `medialake-{s}`, its
  `federatedIdentityCredentials` `medialake-aws`, one `Microsoft.Authorization/roleAssignments`
  at the container's scope, `Microsoft.EventGrid/systemTopics` `medialake-{s}` (from the nested
  deployment `medialake-{s}-topic`), and `systemTopics/eventSubscriptions` `medialake-{s}`.
- No change, create or delete of any `Microsoft.Storage/*` resource.
- The role assignment's role definition id ends in `2a2b9908-6ea1-4ae2-8e65-a410df84e7d1`
  (Storage Blob Data Reader).

Run the what-if a second time with `existingSystemTopicName=SOME_EXISTING_TOPIC` added: no
system topic is created, and the subscription is under the named topic.

## 3. Deploy, redeploy, remove

```
az deployment group create --resource-group "$RG" --name "medialake-$SHORT" \
  --template-file template.json \
  --parameters awsIssuerUrl="$ISSUER" awsRoleArn="$ROLE_ARN" endpointUrl="$ENDPOINT" \
               storageAccountName="$SA" containerName="$CONTAINER" connectorShortId="$SHORT" \
               eventKey="$EVENT_KEY"
az deployment group show --resource-group "$RG" --name "medialake-$SHORT" \
  --query properties.outputs.clientId.value -o tsv
```

Then:
- Deploy again with the same values: it succeeds and changes nothing (the role assignment's name
  is a `guid()` of the container, the identity and the role, so it is the same assignment).
- Deploy again with a new key: only the event subscription changes. (In use, the key comes from
  Media Lake's "Make a new key", shown once; here any test key of the same form will do. Deploy
  within 24 hours of making it: only the newest key and the one before it work.)
- `az eventgrid system-topic event-subscription show --resource-group "$RG" --system-topic-name
  "medialake-$SHORT" --name "medialake-$SHORT" --query destination`: the header
  `x-medialake-key` is listed with `isSecret: true` and its value is not shown.
- `az deployment group show --resource-group "$RG" --name "medialake-$SHORT" --query
  properties.parameters.eventKey`: the key is not shown (secure parameter).
- Remove the five resources by name as in `README.md`, and check the storage account and
  container are unchanged.

Also try one bad value each (the deployment must stop with a clear message and make nothing):
an event key under 32 characters, a short id of 7 characters, a storage account name that is
not in the resource group.

## 4. Open points to check on the first real run

These are the design's section 16 items that only a real run can settle.

| # | Check | How | If it holds | If not |
|---|---|---|---|---|
| V2 | Entra accepts the AWS issuer and the role ARN as subject in a managed identity's federated credential, and exchanges an AWS `sts:GetWebIdentityToken` token (RS256, audience `api://AzureADTokenExchange`) for a storage token. | After the deploy, from the Media Lake connector role: get the AWS token, `POST https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token` with the client id, then List Blobs on the container. Also confirm the token's `sub` claim is exactly the role ARN (not a session ARN). | Build as designed. | Stop: the design (V2) says to ask the owner. |
| V9 | Event Grid sends the secret `x-medialake-key` header on the subscription validation handshake as well as on events. | Watch the Media Lake endpoint's logs during the deploy: the validation request's headers. | The endpoint requires the key on the handshake. | The design's fallback: accept the handshake only for an endpoint in `awaiting_setup` and match the subscription name header. Tell the maintainers. |
| V10 | The portal's **Build your own template in the editor** page has a **Load file** button. | Follow `README.md`'s portal steps once. | Keep "Load file" in the steps. | Change the steps to "paste". |
| V12 | The fields of a real `Microsoft.Storage.BlobCreated` and `BlobDeleted` event, and the one-system-topic-per-storage-account rule. | Record one real event of each kind at the endpoint (Event Grid schema, one per request) and keep it as a worker test fixture. Try to deploy with `existingSystemTopicName` empty on an account that already has a topic: note the error text. | Build the hint parser from the fixtures. | Change the parser to match. |

Also check: the nested deployment gives the system topic the storage account's own region (a
storage account in a region other than its resource group's), and the role assignment's
`principalId` is read correctly from a just-made identity (a "principal not found" error on a
first deploy means Entra replication lag; rerun once and tell the maintainers).
