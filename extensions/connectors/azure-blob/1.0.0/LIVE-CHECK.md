# Live check: Azure Blob Storage connector 1.0.0

Everything in the worker's tests runs against an in-memory Azure and a fake AWS token service.
Nobody has yet shown that the real AWS and the real Azure accept what the worker sends or send
what the worker expects. This is the short script a person runs once, on a dev deployment of
Media Lake and one test Azure subscription, before the connector is offered to anyone. Nothing
here writes to Azure except the test uploads you make yourself.

## What the tests cannot prove

| Design item | Claim | Which step proves it |
|---|---|---|
| V2 | Entra accepts AWS's web identity token (RS256, audience `api://AzureADTokenExchange`) as the client assertion for the managed identity's federated credential (issuer, subject = the connector's role ARN), and the access token reads the container | 2 and 3 |
| V4 | The Lambda runtime's boto3 has `sts.get_web_identity_token` (the tests ran with boto3 1.44.0, which has it; the Lambda runtime's own version was not checked). If it does not, the sign-in row says `WEB_IDENTITY_UNSUPPORTED` | 3 |
| V9 | Event Grid sends the secret header `x-medialake-key` on the subscription's validation request too, so the endpoint's key check passes during the deployment | 2 |
| V12 | A real blob event has the fields the hint parser reads (`eventType`, `data.url`, `data.eTag`, `data.sequencer`, `data.blobType`); the url is `https://{account}.blob.core.windows.net/{container}/{name}` with the name **as it is, not percent-encoded** (seen on a real account, 2026-12-21: names with a space, `#`, `?` and `%20` each arrived as written; the first build assumed the opposite and lost all four); Azure's one system topic per storage account | 5 and 6, and keep each event as a test fixture |
| new | **A listing and a Get Blob Properties call give the same version.** The worker's version is the version id when Azure gives one, else the ETag. The docs say List Blobs returns `VersionId` "when versioning is enabled on the account" without `include=versions`; if it does not, every full check would copy every blob again | 7 |
| new | `Content-MD5` is returned by Get Blob Properties and List Blobs for the blobs a customer uploads (it is absent for a blob made by Put Block List without one; those are copied checked by size only) | 7 |
| new | Entra's token is good for about an hour, and a 401 from Blob Storage after a revoke is recovered by one new sign-in | 3 |
| new | Event Grid retries a delivery the endpoint refused, and the daily full check finds what an event missed | 8 (optional) |

## Before you start

- A dev deployment of Media Lake with this connector type published and with AWS outbound
  identity federation turned on for its AWS account (the connector's role has
  `sts:GetWebIdentityToken` for the one audience; without the account switch the sign-in row says
  `WEB_IDENTITY_DISABLED`). An admin session.
- A test Azure subscription, one storage account (note its **name**), one empty container, the
  **directory (tenant) id**, and rights to deploy a template and to assign roles on the account.
  Do the whole script twice if you can: once with blob versioning off, once on.
- `az` signed in, to read logs and to upload test blobs.

## Steps

1. **Create the connector.** In Media Lake, create an Azure Blob Storage connector with the
   tenant id, storage account and container, and no client id. It ends in "Waiting for setup".
   The setup panel offers the template file. Press "Make a new key" and copy the key: it is
   shown once, and a lost key is replaced by making another. Wait one minute (the endpoint keeps
   a key for up to 60 seconds, so a new key may not work at once). Press "Make a new key" again
   within that minute: *expect* the refusal `SETUP_SECRET_BUSY` and the first key still the one
   to use. Press Check connection now. *Expect:* the row `sign_in` fails with `CLIENT_ID_MISSING`.
2. **Deploy the template (V2 set-up, V9).** Download the template, then in the Azure portal:
   Deploy a custom template, Build your own template, load the file, pick the account's resource
   group, paste the key into the hidden field, create. *Expect:* the deployment succeeds, so the
   event subscription's validation handshake was answered. If it fails with a validation error,
   the endpoint refused the handshake: write down whether the request carried the key header
   (V9) from the webhooks service's logs. Copy the output `clientId`.
3. **Sign-in (V2, V4).** Enter the client id in the connector's settings (edit while it waits).
   Press Check connection. *Expect:* `sign_in` is `pass`. Reading the reason when it is not:
   `WEB_IDENTITY_UNSUPPORTED` is V4 (the runtime's SDK is too old); `WEB_IDENTITY_DISABLED` is
   the AWS account switch; `WEB_IDENTITY_DENIED` is the role's grant; `SIGN_IN_REFUSED` with an
   `AADSTS` number is Entra: look the number up (`AADSTS70021` is "no matching federated
   identity record": the credential's issuer or subject does not match the AWS role,
   `AADSTS700016` is a wrong client id, `AADSTS700211` an issuer not trusted). Write the number
   down: it decides whether the token's shape needs a change. Do not paste any token.
4. **Read.** *Expect:* the row `read` is `pass`. `READ_DENIED` means the Storage Blob Data
   Reader role assignment on the container is missing, still propagating (wait five minutes), or
   names another identity. `CONTAINER_NOT_FOUND` means a wrong container name.
5. **An event (V12).** Check connection again. *Expect:* `events` is `warn` (`NO_EVENT_YET`)
   and the connector activates (warn does not block). Upload one blob:
   `az storage blob upload --auth-mode login --account-name ACCOUNT -c CONTAINER -f clip.mp4 -n live-check/clip.mp4`.
   Within a minute the connector's page shows a last event time, and the blob is copied
   (step 7). If nothing arrives, read the event subscription's delivery metrics in the portal:
   a 401 means the key header did not match; a 4xx other than 401 names the hint field the
   endpoint refused. Keep the body of one real BlobCreated and one BlobDeleted event as fixtures
   under `backend/tests/webhooks`.
6. **A count.** Activation starts a count by itself. *Expect:* the sync history shows a `count`
   entry with the container's blob and byte totals, and nothing was copied by the count.
7. **A copy.** Press Start copy. *Expect:* every block blob in the container becomes an asset of
   the connector, the asset's locations show the Original `live-check/clip.mp4`, and the sync
   ends `completed`. In the copy function's logs there is no `checksum_mismatch`. Also check:
   - **Version consistency (new).** Start a second copy straight away. *Expect:* it queues
     nothing (objects created and updated both 0). If it queues every blob again, a listing and
     a properties call disagree about the version: write down which one has the version id.
   - **MD5 (new).** A blob uploaded with `az storage blob upload` has a `Content-MD5`; the copy
     log's `verified` is `md5`. A blob made by a large block upload may have none; its copy
     ends `verified: size`. Both are fine.
   - **An overwrite.** Upload `clip.mp4` again with other bytes: *expect* a second version of
     the same asset within a minute. **A delete:** *expect* the asset kept and marked removed
     (or in the trash, if the connector is set to move it).
   - **Skipped blobs.** Upload a page blob (`--type page`), an append blob (`--type append`)
     and a blob set to the Archive tier (`az storage blob set-tier --tier Archive`). *Expect:*
     none is copied; the connector's page shows them as skipped with the reasons
     `page_blob_unsupported`, `append_blob_unsupported` and `archive_tier`. Move the archived
     blob back to Hot (rehydration takes hours): the next full check copies it.
8. **Optional: a missed event.** Pause the event subscription in the portal, upload a blob,
   resume it. *Expect:* the blob is found by the next full check (run Sync Now to see it
   at once).
8b. **A new key on a working connector.** Press "Make a new key" and confirm. Copy the key and
   wait one minute. *Expect:* an upload still arrives with the old deployment (the old key keeps
   working for 24 hours). Deploy the template again with the new key: *expect* the next upload
   arrives. Make two new keys more than a minute apart and do not deploy: *expect* the
   subscription's deliveries fail with a 401, because only the newest key and the one before it
   work and the key the deployment holds is now two keys old.
9. **Delete.** Delete the connector. *Expect:* open uploads aborted, the landing bucket kept,
   and nothing changed in Azure. Delete the template's resources yourself, by name
   (`medialake-{shortId}`): the managed identity, the system topic and the subscription.

## What to write down

For each step: the time (from `date -u`), pass or fail, and for a failure the Entra `AADSTS`
number or the Azure error code and the log entry. Do not paste tokens, assertions, the event key
or blob contents anywhere.
