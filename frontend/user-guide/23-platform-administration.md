---
part: admin
---

# Platform administration

**You want to:** run the deployment itself — create and retire tenants, set what
new tenants start with and what their admins may change, connect other AWS
accounts and regions, and keep an eye on health, failures, audit and cost.

Everything here is under **Platform** in the left rail ([open](app:/platform)) and
spans every tenant. It needs platform authority: a tenant administrator, even one
with full access to their own tenant, does not get it. Tenant-level settings stay
under **Settings** (see [Workspace settings](22-workspace-settings.md)).

The lane has three groups:

- **Identity** — Overview, Global Users, Tenant Management, Tenant Defaults,
  Release flags, Delegation;
- **Health** — Platform observability, Failed messages, Activity, Cross-domain cost,
  Service console;
- **Env** — Accounts & Regions, Search Indexes.

The **Platform** overview counts users across all tenants and tenants, with a
card for each page.

## Before you add tenants

A sensible order:

1. Review **Accounts & Regions**, so connectors can reach buckets where they live.
2. Set **Tenant Defaults**, so new tenants start with the right settings.
3. Add tenants.
4. Look at **Platform observability** once there is traffic.

The platform setup checklist under User Guide & Setup → Setup tracks the same items,
plus the onboarding policy on Settings → General.

## Tenants

Open **Tenant Management** ([open](app:/platform/tenants)).

### Add a tenant

1. Click **Add Tenant**.
2. Enter the **Tenant Name**.
3. Under **First Administrator**, either **Pick existing user** or **Invite new
   admin** with their **Admin Email**, **First Name** and **Last Name**. The tenant
   is provisioned with this administrator so it is never left without access;
   they receive an invite email.
4. Set its **Limits** — **Max Users**, **Max Storage (GB)**, **Max Assets**, **Max
   Collections** — and its **Settings** (**API Keys**).
5. Create it.

### Manage a tenant

Each row's menu offers:

- **Edit** — tabs for **General**, **Limits**, **Settings** and **Branding**
  (**Logo URL**, **Primary Color**, **Application Name**);
- **Face indexes** — see below;
- **Deactivate** or **Suspend** an active tenant, and **Reactivate** an inactive
  or suspended one;
- **Delete Tenant** — only for an inactive or suspended tenant. You type the
  tenant id and tick **I understand this permanently erases all of this tenant's
  data.** It cannot be undone.

The default tenant cannot be deactivated, suspended or deleted.

To work inside a tenant, use **Switch organization**; the settings pages then show
that tenant.

### Face indexes

From a tenant's menu, **Face indexes** lists its face indexes. Every tenant has a
default index, provisioned with the tenant, plus up to ten custom ones. Faces are
never searched across tenants.

- **Create face index** — set a **Slug** (lowercase letters, digits, hyphens,
  underscores and dots, up to 32 characters, fixed afterwards; `default` is
  reserved), a **Display name**, which entity types enroll new identities into it
  (**Default destination for future enrollment**), and whether to **Include in
  face search**. Existing identities are not moved.
- **Erase face index** — deletes the index and every face template in it. You type
  the slug and acknowledge that biometric data is permanently erased. Identities
  keep their records and can be re-enrolled into the default index.

This page needs face-index read access, separate from tenant management.

## Global users

**Global Users** ([open](app:/platform/users)) lists every user across all tenants
with their **Tenant** and **Status**. To add or change a user, switch to their
tenant and use Settings → Users (see
[Users, teams and permissions](21-users-teams-permissions.md)).

## Tenant defaults

**Tenant Defaults** ([open](app:/platform/tenant-config)) holds the **Default
tenant settings**: the settings new tenants start with — **API Keys**. A tenant
admin can change it for their own tenant if delegation allows it. Turning **API
Keys** off for a tenant blocks new keys and stops its existing keys within
about a minute.

## Release flags

A release flag switches a new feature on or off for everyone, without a deploy.
**Release flags** ([open](app:/platform/release-flags)) lists every flag with its
description, **Default**, **Owner**, **Remove by** date and whether the value is set
by an admin or is the default. A flag whose remove-by date has passed is marked
**Overdue**.

Only a platform administrator can flip a flag. Use the switch on a row; a flip reaches
people within about a minute, and they do not need to sign in again. **Reset to
default** appears when an admin has set a value. It removes that value, so the default
applies again. If the list could not be loaded, the page shows a warning and no
switches, so you never flip a flag against a state the server did not report. When no
flag exists, the page says so.

Every flip is recorded in the audit log with who made it. If a flip cannot be
recorded it is not saved: the switch stays where it was and the page says the change
was not saved. Try again in a moment.

## Delegation

**Delegation** ([open](app:/platform/delegation)) sets, for the tenant you are
working in, which capabilities its tenant admins may change. Each capability —
Branding, Feature toggles, Onboarding experience, Tenant limits,
Schemas, Prompts, Templates, Node presets, Connectors, Bucket infrastructure, and
more — has a posture:

- **Delegated** — the tenant admin may change it;
- **Reserved** — only a platform administrator may;
- **Forced** — fixed to the value you set with **Force value**.

Reserving or forcing a capability asks you to confirm, because it locks it for
every tenant admin in that tenant. They see **Set by your platform
administrator**.

## Accounts and regions

**Accounts & Regions** ([open](app:/platform/regions)) manages satellite regions,
so media is processed close to its data. Each row shows the region, **Status**,
**Type** (Primary, Same Account, Cross-Account (Same Region), Cross-Account
(Cross-Region)), its connectors and pipelines, and **Layer Sync** and **Artifact
Sync** state.

- **Enable Region** — pick a **Region** and a **Display Name** to register a
  satellite in this account.
- **Add Account/Region** — **Cross-Account Onboarding** in three steps:
  1. **Account Details** — the 12-digit **Target Account ID**, the **Regions** and
     a **Display Name**; then **Generate Template**.
  2. **Deploy Template** — **Download Template** (or **Open CloudFormation
     Console**) and deploy it in the target account. The step shows the
     **External ID**, the **Media Lake Principal** and a **Trust Policy** to copy
     if you create the role by hand. The template expires.
  3. **Validate Connection** — paste the **Trust Role ARN** and **Execution Role
     ARN** from the stack outputs. On success, satellite provisioning starts.
- **Sync** refreshes a satellite; **Decommission** removes all of its resources.

## Observability

**Platform observability** (**Platform → Observability**) starts with the
**Health timeline**: one row per domain on a shared time axis (1h, 6h, 24h — the
default — 7d, 30d), with deploys and alarm transitions marked. Hover a band for
its issues; click it, or a card under **Services**, to open that domain. Below are
API requests, errors and p95 latency.

A domain's page has **Overview**, **Functions** and **Queues** tabs, and a
**Self-test** — **Run checks** runs its real dependency checks, the only way to
tell an idle service from a broken one.

### Failed messages

**Failed messages** ([open](app:/platform/observability/dlq)) collects messages that
exhausted their retries, grouped by domain and error code, across every tenant.
Filter by status, severity and domain, search error codes and queues, or enter a
**Tenant** to see one tenant's messages (`PLATFORM` shows messages that carried no
tenant). Each message in a group shows its tenant. With a **Tenant** entered,
**Replay all** and **Discard all** act only on that tenant's messages.

- Open a message to see the **Original message**, then **Replay**, edit it and
  **Replay with edits**, or **Discard**. A discard needs a **Reason (recorded and
  audited)**.
- On a group, **Check eligibility** first, then **Replay all** or **Discard all**.
  Large groups are processed in batches; run the action again for the rest.

Replay and discard are granted separately from read access to this page.

## Activity, cost and the console

- **Activity** ([open](app:/platform/activity)) is the cross-tenant activity trail —
  the same viewer as Settings → Activity, opening with **Show events across all
  tenants** already on.
- **Cross-domain cost** ([open](app:/platform/cost)) shows spend across every domain
  that publishes cost facts, for the **Last 7 days**, **Last 30 days** or **Last 90
  days**, **By domain** or **By dimension**. It reports **Priced facts** and
  **Unpriced facts** separately and can be reconciled against the AWS bill (**Run
  now**).
- **Service console** ([open](app:/platform/console)) runs read-only preset
  diagnostics and free-form OpenSearch and Neptune queries, optionally across all
  tenants, and shows vector index statistics. Write operations are rejected.

## Search indexes

**Search Indexes** ([open](app:/platform/search-indexes)) manages search index
configuration and mappings. **Create Index** chooses an **Index Type** and
**Storage Backend** (OpenSearch or S3 Vectors) and, for vector indexes, the
dimensions, similarity metric, modality and model. Indexes can be **Activate**d,
**Deactivate**d or deleted. When an index's mapping no longer matches its schema,
its details show **Mapping drift** (new fields, type changes, removed fields);
review it, then **Apply Mapping**.

## Tips

- Set **Tenant Defaults** and **Delegation** before adding tenants; both are easier
  to get right once than to fix per tenant.
- Use **Check eligibility** before a bulk replay to see how many messages would
  actually go.
- When a domain looks quiet, run its **Self-test** before assuming it is healthy.

## When it goes wrong

- **Delete Tenant is missing from the menu** — only inactive or suspended,
  non-default tenants can be deleted. Deactivate or suspend it first; the default
  tenant can never be deleted.
- **Default tenant settings could not be loaded** — Tenant Defaults will not let you
  toggle anything against a state it could not read. Reload.
- **Connection validation failed** — the CloudFormation template was not deployed
  correctly in the target account, or the role ARNs do not match its outputs.
- **The deployed CloudFormation stack is outdated** — ask the account owner to
  update the stack to the latest version.
- **A connector cannot be created for a bucket's region** — that region has no
  enabled satellite. Enable it here, then retry.
- **Failed-message counts hit the scan limit** — the totals are a lower bound, not
  exact. Narrow the filters.
- **Some consumption could not be priced** — unpriced usage is counted but never
  added to the total, so real spend is higher than shown.
- **These figures disagree with the AWS bill** — reconciliation found drift; check
  for a stale rate or a double-counted fact.
- **Face enrollment is switched off for this deployment** — no new face index can
  be created; existing ones can still be edited or erased.
- **The custom-index limit has been reached** — erase a custom face index before
  creating another.
- **This looks like a write operation and will be rejected** — the service
  console is read-only.

See also [Storage and integrations](20-storage-and-integrations.md) and
[Troubleshooting](24-troubleshooting.md).
