# Media Lake: Azure Blob Storage connector, customer side

`template.json` is one Azure Resource Manager (ARM) template. It sets up your Azure subscription
so Media Lake can read one blob container and receive that container's change events. Media
Lake's AWS role signs in to Microsoft Entra ID through a federated credential on a managed
identity, so no account key, SAS token or client secret is made or stored.

Media Lake gives you this file from the connector's setup screen with its own values already
filled in (the AWS issuer, the AWS role, the event address, the storage account, the container
and the connector's short id). The only value you type is the event key, into a hidden field.
The file you download holds no secret.

## What it makes

`{s}` is the connector's 8-character short id. Everything is made in the resource group you
deploy into, which must be the storage account's resource group.

| Resource | Name | What it is for |
|---|---|---|
| User-assigned managed identity | `medialake-{s}` | The identity Media Lake signs in as. |
| Federated identity credential on it | `medialake-aws` | Lets only the one Media Lake AWS role, from the one AWS issuer, sign in as that identity. |
| Role assignment | Storage Blob Data Reader on the one container | Lets that identity list and read the container's blobs. Nothing else. |
| Event Grid system topic | `medialake-{s}` | The source of the storage account's blob events. Made only when you leave `existingSystemTopicName` empty. |
| Event Grid event subscription | `medialake-{s}` | Sends blob created and blob deleted events for this container only to Media Lake, one event per request, with the event key in a secret header. Retries for up to 24 hours (30 tries). |

The template also runs one nested deployment, `medialake-{s}-topic`, which makes the system
topic in the storage account's own region. It is a deployment record, not a resource.

The storage account, the container and the blobs are only read. The template never creates,
changes or deletes them, and it uses no account key or SAS.

Azure allows one Event Grid system topic per storage account. If your storage account already
has one (look under the storage account's **Events** page, or **Event Grid System Topics**),
type its name in `existingSystemTopicName`. The template then adds only the subscription to it.

## Before you start

1. **Make the connector in Media Lake first.** The event subscription's address must be live
   while the template deploys: Event Grid sends a validation request to it during the
   deployment, and the deployment fails if Media Lake does not answer.
2. In the connector's setup panel in Media Lake, press **Make a new key** and copy the key. The
   key is shown once: Media Lake never shows a stored key again. If you lose it, make another.
   Then wait one minute before you deploy: Media Lake's endpoint keeps a key for up to a minute,
   so a new key may not work at once. Download the template from the same panel.
3. The subscription must have the `Microsoft.EventGrid` and `Microsoft.ManagedIdentity`
   resource providers registered (Subscription, **Resource providers**). Registering needs a
   subscription-level right (for example Contributor on the subscription); ask your
   subscription owner if they are not registered.

## Rights the deploying person needs

Least privilege, all on the storage account's resource group or narrower:

| Built-in role | Scope | Why |
|---|---|---|
| Managed Identity Contributor | the resource group | Makes the identity and its federated credential. Also allows running the deployment (`Microsoft.Resources/deployments/*`). |
| EventGrid Contributor | the resource group | Makes the system topic and the event subscription. |
| Reader | the storage account | Reads the storage account's region and id. |
| Role Based Access Control Administrator, with the condition "allow only Storage Blob Data Reader, assigned to service principals" | the storage account (or the container) | Makes the one read grant. Without the condition this role can assign any role at that scope. |

User Access Administrator or Owner on the storage account also allow the role assignment, but
they are wider. You can remove these roles once the deployment has succeeded. Keep them if you
want to deploy again (for example to rotate the key) or to remove the resources later.

## Portal steps

1. In the Azure portal, search for **Deploy a custom template** and open it.
2. Choose **Build your own template in the editor**.
3. Choose **Load file** and pick the `template.json` you downloaded from Media Lake (if your
   portal shows no such button, open the file in a text editor and paste its whole content
   into the editor instead). Choose **Save**.
4. Pick the subscription and the **storage account's resource group**.
5. Paste the event key into **Event Key** (the one hidden field). Leave **Existing System Topic
   Name** empty unless your storage account already has a system topic (see above). Leave the
   other fields as filled in.
6. Choose **Review + create**, then **Create**. Wait until the deployment says it is complete.
7. Open the deployment's **Outputs** and copy **clientId**.
8. In Media Lake, paste the client id into the connector's setup screen, then choose **Check
   connection**.

## How to check it worked

- The deployment shows **Your deployment is complete** and lists the resources above.
- The identity `medialake-{s}` (Managed Identities) shows one federated credential,
  `medialake-aws`, with Media Lake's issuer and role.
- The container's **Access control (IAM)**, **Role assignments**, shows `medialake-{s}` with
  Storage Blob Data Reader.
- The event subscription `medialake-{s}` (Event Grid System Topics, the topic, Subscriptions)
  shows provisioning state **Succeeded**.
- In Media Lake, **Check connection** passes.
- Upload a test blob into the container. It appears in Media Lake after the event arrives, and
  the subscription's metrics show a delivered event, not a failed one.

## How to remove it

An ARM deployment has no one-step delete. Delete the resources by name, in this order, in the
storage account's resource group:

1. Event subscription `medialake-{s}` on the system topic.
2. Event Grid system topic `medialake-{s}`, only if this template made it. If you named an
   existing topic, keep it: other subscriptions may use it.
3. Role assignment of Storage Blob Data Reader to `medialake-{s}` on the container (the
   container's Access control (IAM), Role assignments).
4. Federated credential `medialake-aws` on the identity.
5. Managed identity `medialake-{s}`.

Deleting the identity also ends the federated credential; deleting its role assignment first
avoids a leftover assignment shown as "Identity not found". Your storage account, container and
blobs are not touched. Then delete the connector in Media Lake.

## How to rotate the event key

1. In the connector's setup panel in Media Lake, press **Make a new key** and copy the key. It
   is shown once. Wait one minute.
2. Deploy the same template again (steps above) into the same resource group with the new key,
   within 24 hours. The deployment updates the event subscription's secret header in place; the
   other resources stay as they are.

The key you used before keeps working for 24 hours after you make a new one, so no events are
lost between the two steps. Only the newest key and the one before it work. If you make two new
keys within 24 hours, the oldest key stops working at once, and events sent with it are refused
until you deploy with a newer key. Media Lake refuses a second new key less than a minute after
the first.

## What Media Lake can and cannot do with it

Can:
- List and read the blobs of that one container (Storage Blob Data Reader), and only when signed
  in from the one AWS role named in the federated credential.
- Receive an event notice (the blob's address, the event type and a few of the blob's
  properties; never the blob's data) when a blob in that container is created, replaced or
  deleted.

Cannot:
- Write, delete or change any blob, the container or any setting of the storage account.
- Read any other container, storage account or resource in your subscription.
- Get an account key or make a SAS token. The read grant is on the container, and Microsoft
  documents that the user delegation key a SAS needs can only be requested with a grant on the
  storage account or wider.
- Be reached by any other AWS role or account: the federated credential trusts one issuer and
  one subject only.

The event key only proves to Media Lake that an event came from your subscription. It reads
nothing in Azure. Media Lake treats every event as a hint and reads the blob before it copies
it or marks it removed.
