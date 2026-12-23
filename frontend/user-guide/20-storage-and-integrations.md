---
part: admin
---

# Storage and integrations

**You want to:** connect an S3 bucket so its files become assets, keep an eye on
ingestion, and store the credentials your pipelines and agents use to reach
external services.

Two pages do this work. **Storage Connectors** ([open](app:/settings/connectors),
under **Settings → Data**) brings media in. **Integrations**
([open](app:/workflows/integrations), under **Workflows → Library**) holds the
secrets external services need. They are separate on purpose: a connector reads
your bucket with an AWS role, while an integration stores an API key, a password,
an OAuth client or a role for a service outside Media Lake.

You need the connector list permission to see Storage Connectors at all, and the
create permission to see **New Connector**. Integrations needs integration read
access. If an entry is missing from the lane, you do not have that permission —
ask an administrator (see [Users, teams and permissions](21-users-teams-permissions.md)).

## Connect an S3 bucket

1. Open **Settings → Storage Connectors** and click **New Connector**. The
   **New Storage Connector** wizard has four steps.
2. **Select Type** — choose **Amazon S3**.
3. **Basic Config** — pick the bucket under **Bucket Name**. The list shows buckets
   in this account and in any account onboarded under Platform → Accounts &
   Regions, with their region; buckets already in use are marked *connected* and
   cannot be picked. Give the connector a **Connector Name** (required), an
   optional **Description**, and an optional **Base Prefix** to connect only part
   of the bucket.
4. **Advanced Settings** — all optional:
   - **Concurrency**: how many objects are processed at once. Higher is faster
     but uses more resources.
   - **Deduplication**: switch on **Enable deduplication**, choose a **Strategy**
     (Merge into one asset, Auto-link duplicates, Link with review, Independent
     copies, Prevent duplicates) and whether to **Compute checksum for
     deduplication**.
   - **Filter Mode**: **Allowlist (include only)** or **Denylist (exclude)**, with
     **Include Patterns** and **Exclude Patterns**, one per line or comma-separated.
   - **Cross-account role ARN**: the IAM role in the bucket's account that Media
     Lake assumes. A unique External ID is generated for you.
5. **Review** — check the provider, name, bucket, region, prefix, deduplication and
   role, then click **Create**.

### What Create sets up

Creating a connector provisions its own infrastructure, in the bucket's account
when the bucket lives elsewhere:

- an SQS ingestion queue and a dead-letter queue (DLQ) for messages that keep
  failing;
- an EventBridge rule that sends the bucket's new-object events to that queue;
- a worker function, built from the published connector version, running on a
  role scoped to this one bucket, its queues and the Asset Service;
- a CloudWatch error alarm and an S3 Inventory configuration.

If any step fails, everything created so far is torn down before the error is
returned, so a failed create does not leave resources behind. Source objects in
your bucket are never modified or deleted by a connector.

After provisioning, Media Lake checks connectivity. When the checks pass the
connector becomes **Active** and starts ingesting. When they do not, it stays
**Paused** until the connectivity test passes and you resume it.

### Bring in what is already there

New objects arrive on their own through the event rule. Objects that were in the
bucket before you connected it are not picked up until you run a sync: click
**Sync** on the card, or **Sync Now** on the connector's page. The page shows
**Sync in progress** with its current phase and a **Cancel sync** button; finished
runs appear under **Sync History**.

Under **Sync History**, **Details** on a run opens its live view. While the sync
runs it shows the objects processed out of the total with the error count, each
stage (S3 Batch listing, the intake Lambda, the work queue, the consumer and the
ingestion queue) with its backlog and rate, an estimate of the time to drain, and
the most recent log lines. **Max concurrency**, **Batch size**, **Batching window
(s)**, **Lookups per invocation** and **Reserved concurrency** change how fast the
shared consumer works through the backlog; **Apply** affects every running sync and
stays until changed again.

When objects fail, **Failed objects** counts them by reason and by top-level
prefix. **Retry all** retries every failed object and **Retry these** retries one
reason or one prefix; both run in the background, however many objects there are,
and the panel shows how many are queued so far. **Show objects** lists the first
200 with **Retry** for each. The run's counts update as objects recover, and the
panel closes once none are left.

## Connect a Google Cloud Storage bucket or an Azure Blob Storage container

These two connector types copy your objects into a bucket Media Lake makes for the
connector (its *landing bucket*) and register each copy as an asset. Media Lake never
writes to or deletes from your storage, and it stores no cloud key: it signs in with a
short-lived identity that your side trusts. A platform administrator must first turn on
the deploy setting `connectors.outbound_identity_federation`.

1. Open **Settings → Storage Connectors**, click **New Connector** and choose
   **Google Cloud Storage** or **Azure Blob Storage**.
2. Fill in where the media lives. For Google: **Project ID**, **Project number** and
   **Bucket**. For Azure: **Directory (tenant) ID**, **Storage account** and **Container**.
   **Include** and **Exclude** patterns, **When an object is deleted** (keep the asset or
   move it to the trash) and the **Full check** schedule are optional.
3. Click **Create**. The connector shows **Waiting for setup** and takes in nothing yet.
4. Open the connector. The **Set up your side** panel lists the steps:
   - **Get the template**. For Azure, **Download the template**: a file for the Azure
     portal's *Deploy a custom template* page with Media Lake's values filled in. For
     Google, the panel names the Terraform folder to deploy and the values to give it.
   - **Make a new key**. The key is shown once; copy it, and wait one minute before you
     deploy.
   - Deploy the template in your own cloud account and paste the key into its hidden
     field. On Azure the subscription needs the `Microsoft.Storage` resource provider
     registered.
   - If the panel lists outputs (Azure: **Client ID**), copy them from your deployment
     and click **Save**.
   - Click **Check connection**. Media Lake signs in to your side, reads the source and
     looks for events. When it passes, the connector becomes **Active**.
5. Under **Before the first copy**, click **Count objects** to see how much is there,
   then **Start copy**. Your cloud provider bills you for data leaving it.

From then on a new or changed object becomes an asset within seconds, and the full check
(daily by default) catches anything an event missed. What to expect:

- Each asset's **Details** shows an **Original** location: where the object lives in your
  cloud, and whether it is still there.
- New bytes at the same name make a new version of the same asset. A change that leaves
  the bytes alone (an Azure metadata change, the same file uploaded again) copies nothing.
- A rename or move in your cloud makes a new asset; the old one is marked removed.
- Azure page blobs, append blobs and blobs in the archive tier are not copied; each is
  recorded as skipped, with the reason.
- Deleting the connector leaves the copies and the landing bucket. Remove your own
  deployment in your cloud account yourself.

## Read the connectors page

- The chips above the grid count **healthy**, **degraded** and **error**
  connectors. Connectors that need attention sort to the top.
- The summary cards show **Total Connectors**, **Objects in Queue**, **Critical
  Alerts** and **Queue Activity Trends** for the last seven days.
- Filter the grid with **All Connectors**, **Healthy** or **Needs Attention**.
- Each card shows the bucket, region, prefix, version, **Queue** and **DLQ**
  depth, and whether uploads are on. From a card you can **Sync**, **Pause** or
  **Resume**, **Upgrade** when a new version is available, edit in place, or open
  **Details**.

If the badge reads **Live updates paused — retrying**, the live queue feed
dropped; the numbers refresh again once it reconnects.

## Work with one connector

Open a card to reach the connector's page. Along the top are **Test
Connectivity** and **Sync Now**; the tabs are:

- **Overview** — **Health Status**, **Activity (24h)**, the queue and DLQ
  figures (**SQS DLQ Depth**, **Lambda DLQ Depth**, **Human Review Pending**,
  **Last 24h Failed**) and **Recent Failures (24h)**.
- **Explorer** — the **S3 Explorer**. Browse the bucket and see each object's
  **Registration** (Registered, Excluded by prefix, Pending duplicate review,
  Failed, Not yet registered). From a folder you can **Include this prefix** or
  **Exclude this prefix**, which updates the connector's paths, and **Create
  folder**. A registered object links to **View asset**; a failed one to **View
  trace**.
- **Debug** — the **Debug Console**. **Trace an object** by its S3 URI to see the
  steps it went through and the one that decided its outcome, and browse **Recent
  invocations** filtered by outcome and origin (realtime or sync).
- **Configuration** — connection details, roles, prefix allowlist and denylist,
  deduplication, concurrency and batch size. **Edit Configuration** changes them.
- **Sync History** and **Version History** — past syncs, and upgrades and
  rollbacks.

**Test Connectivity** runs four checks — **Assume Role**, **List Bucket**,
**Read Objects** and **EventBridge** — and shows which one failed.

**Upgrade** moves the connector to a newer worker version. A failed upgrade
leaves it on its previous working version; you can retry or roll back.

## Let a TAMS store announce new media

A TAMS connector finds new media in one of two ways,
chosen under **How new media is found** in its settings:

- **Check on a schedule** (the default) — Media Lake asks the store every few
  minutes. It needs only the read-only store integration, and nothing in Media
  Lake is reachable from outside.
- **Webhook from the store** — the store tells Media Lake as soon as a watched
  source changes, by calling a Media Lake web address made for this connector.
  New media shows up within seconds instead of minutes.

Webhook mode needs a **Write integration** for the same store whose app client
has the read and write scopes and not admin (add delete too if the connector also
creates sources for derived assets). Saving checks it, and refuses an integration
that does not qualify. **Safety check every (minutes)** (1 to 60, default 5) sets
how often every source is checked anyway: a notification the store fails to send
is caught within that time, and a stream that stops is reported as stalled within
about two minutes plus that time.

The web address is public, because the store cannot sign in to Media Lake: it
sends a secret key with every call, and Media Lake refuses any call without it.
Each connector has its own key, kept in AWS Secrets Manager and never shown.

On the connector's page, **Store webhook** shows how the subscription is doing:

- **Setting up** — Media Lake is creating the webhook. The connector keeps checking
  on a schedule meanwhile.
- **Active** or **Repairing** — the store is notifying Media Lake. Repairing means
  the last check found the store's webhook changed or stopped and put it right.
  **Last notification** and **Last repaired** show when.
- **Not working** — the webhook could not be checked twice in a row. Media is still
  found by the safety check; fix the cause the page names.
- **The store webhook could not be set up** — the page names the reason. Fix it,
  then click **Try again**.
- **Turning off** — after a switch back to **Check on a schedule** or a delete.

While the webhook is being set up or turned off, changing the connector's
settings, pausing it or deleting it is refused until it has finished.

**Rotate key** replaces the connector's key. The store keeps working during the
change; the dialog says how long the old key keeps working. It is unavailable
while a rotation is still running. Keys are also rotated every 30 days on their own.

### When the store deletes old media

A store can delete media after a time. A live source's timeline then shows where
its media still begins: the player shades the part the store no longer holds and
**Available from** gives the time, and playing or seeking before it moves to where
the media begins. A source or cut whose media is all gone shows **No longer in the
store** instead of the player, and its card shows **Not in store**. The asset and
its analysis results are kept. The connector's sources list shows **Available
from** for each watched source.

### When the times do not match the picture

A TAMS store stamps each piece of media with a time. The TAMS standard is TAI, which
runs 37 seconds ahead of UTC, and some stores stamp UTC instead. **Store clock** in
the connector's settings says which one this store uses: **TAI (TAMS standard)**, the
default, or **UTC (Unix time)**. Choose UTC when the times on a live source's page
are 37 seconds behind the picture.

**Clock offset (seconds)** is for a store whose stamps run a fixed amount early or
late: a positive number when the times shown are behind the picture, a negative one
when they are ahead. Leave it at 0 when they match.

Each new hour of a live source starts on the real hour by this clock. Hours already
made keep their times, and the hour open when you change the setting may overlap the
next or miss up to the difference, once.

Operators: leftover store webhooks and key rotation are covered in the TAMS
webhooks runbook in the repository's knowledge base
(`openwiki/runbooks/runbook-tams-webhooks.md`).

## Monitor every connector

Click **Monitoring** on the connectors page ([open](app:/settings/connectors/monitoring)).
**Connector Monitoring** charts SQS queue and Lambda metrics across all
connectors for a **Time window**: **Queue backlog**, **DLQ depth**, **DLQ oldest
age**, **Errors** and **Invocations**, with an aggregate chart and a sparkline per
connector.

## Delete a connector

**Delete Connector** asks what happens to the assets it registered — **Keep
assets (detach connector)**, **Orphan assets (detach, keep visible)** or
**Archive assets (hide from default views)** — and you type the connector name to
confirm. The connector's infrastructure is removed; the objects in your bucket are
never touched.

## Store credentials as integrations

An integration is a stored connection record; its credential is kept in AWS
Secrets Manager and shown masked. Pipelines and agents reference the integration,
so the secret never sits in a pipeline definition.

1. Open **Workflows → Integrations** and click **Create Integration**.
2. Fill in a **Name** and an optional **Description**. The technical key the
   platform resolves the credential by is derived from the name (lowercased and
   hyphenated, made unique if another integration already uses it); you never type
   it, and it stays fixed if you rename the integration later.
3. Choose a **Type** (Inference Provider, Search Provider, Storage Connector,
   Pipeline Node, Notification Channel, Custom, Secure Value) and an **Auth
   Method** (Basic Auth, API Key, OAuth2 Client Credentials, OAuth2 Authorization
   Code, AWS IAM Role, Opaque Value). The credential fields change with the
   method.
4. Set the **Provider**. When you create an integration from a node, the provider
   is set by that node and locked, because pipelines refuse an integration for a
   different provider.
5. Optionally add **Tags** (up to 20) and **Enable rotation reminders** with a
   **Rotation interval (days)** between 1 and 365.

Open an integration to see its status, health, provider, tags and masked
credentials, and its **Audit trail** tab. **Test connection** runs the test for the
integration's provider and shows what it checked, whether each check passed, the
reason for a failure and what it learned. For a TAMS store it asks the store's token
endpoint for a token, checks the scopes it grants and calls the store, then shows the
store and token hosts, the granted scopes and the store's API version. For other
providers it confirms Media Lake can read the stored secret; it does not contact the
external system.

### Rotate a credential

Click **Rotate Credentials**, enter every replacement field for the auth method,
and confirm. The new value replaces the old one immediately. Anything still using
the old value keeps working only until its cache expires, up to 15 minutes, so
rotate the key at the provider and in Media Lake together.

With rotation reminders on, the list shows when a rotation is due or overdue.

## Tips

- Connect a prefix rather than a whole bucket when only part of it is media — it
  keeps the queue quiet and the asset list clean.
- Run **Test Connectivity** after changing the bucket's policy or the
  cross-account role; it names the failing permission.
- Prefer one integration per external account and reuse it across pipelines, so
  a rotation is one change.

## When it goes wrong

- **Bucket and prefix already connected** — another connector already covers that
  bucket and prefix. Choose another bucket or a non-overlapping prefix.
- **Create fails with no worker version** — no connector worker version has been
  published yet. Nothing is broken; publish a version, then create again.
- **Create fails because of the region** — the bucket is in a region with no
  enabled satellite. Enable one under Platform → Accounts & Regions (see
  [Platform administration](23-platform-administration.md)).
- **The connector stays Paused after create** — connectivity did not pass. Run
  **Test Connectivity**: *Assume Role* means the role does not trust Media Lake or
  the External ID differs; *List Bucket* and *Read Objects* mean the role lacks
  `s3:ListBucket` or `s3:GetObject`; *EventBridge* means EventBridge notifications
  are not enabled on the bucket.
- **Sync is refused** — a paused connector cannot sync; resume it first. If a sync
  is already running you are told so; wait for it or cancel it.
- **A sync fails before it starts listing** — each running sync reserves Lambda
  concurrency for its intake function (300 by default). The message says how much
  could be reserved: wait for other syncs to finish, or ask an administrator to
  lower `connector_sync.intake_reserved_concurrency` or raise the account's Lambda
  concurrency quota.
- **Retry is refused** — only one background retry runs per sync, and none while
  S3 Batch is still listing; wait for the current one to finish.
- **Objects are in the DLQ** — open the connector's **Debug** tab and trace one to
  see where it stopped, and fix the cause. Messages from a connector's DLQ are
  escalated to the platform's **Failed messages** inbox, where a platform
  administrator can replay them (connectors in another account are not
  escalated). See [Platform administration](23-platform-administration.md).
- **An integration cannot be deleted** — it is still referenced. The dialog lists
  what uses it; remove those references first.
- **This integration changed since you opened it** — someone else saved it.
  Reload and make your change again.
- **Fill in every credential field before rotating** — rotation needs the complete
  replacement credential, not just the field that changed.

For more symptoms, see [Troubleshooting](24-troubleshooting.md).
