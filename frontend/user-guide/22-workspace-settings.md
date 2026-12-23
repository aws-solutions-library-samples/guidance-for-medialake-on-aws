---
part: admin
---

# Workspace settings

**You want to:** check how your tenant is configured, set its look, issue API keys,
tune how search behaves, and manage how entity pages are shown — and know where
your own profile settings live.

Everything here is under **Settings** in the left rail ([open](app:/settings)). The
lane groups it as **General** (Overview, General, Appearance, API Configuration),
**Access** (see [Users, teams and permissions](21-users-teams-permissions.md)),
**Review** (see [Review](16-review.md)) and **Data** (Search Profiles, Storage
Connectors — see [Storage and integrations](20-storage-and-integrations.md) —
and Image Credits).

Each entry, and each card on the overview, appears only if you have access to
the page behind it, so the overview is also a map of what you can change.

## The overview

**Settings** shows your tenant's summary and a card for each area you can open:
**Users**, **Teams**, **Permissions**, **Storage Connectors**, **Appearance**,
**API Configuration** and **Activity**.

## General: tenant configuration

**General** ([open](app:/settings/general)) is titled **Tenant Configuration**. It
shows the tenant you are working in:

- its name, the **Default** chip if it is the deployment's default tenant, and its
  **Tenant ID**;
- **Limits** — **Max Users**, **Max Storage (GB)**, **Max Assets**, **Max
  Collections**;
- **Settings** — which settings are on for this tenant.

This page reads the configuration; limits and settings are managed by platform
administrators (see [Platform administration](23-platform-administration.md)).

Platform administrators also see an **Onboarding** card here:

- **Greet new users automatically** — when off, the welcome dialog and first-visit
  tour prompts no longer appear by themselves. Tours, checklists and this guide
  stay available from Help.
- **Reset platform setup** — marks the platform setup checklist as not yet
  completed, so it is offered again.

## Appearance and branding

**Appearance** ([open](app:/settings/appearance)) is where everyone picks a theme
and a light or dark mode.

If you administer the tenant's settings, the page has two tabs instead:

**Themes**

1. Under **Organization Defaults**, choose the **Default Theme** applied to new
   users who have not chosen one, the **Default Color Mode** (Light or Dark), and
   whether new users start with **Reduce effects by default**.
2. Under **Primary Color Lock**, switch on **Lock primary color** to force every
   user's primary color to the **Locked color**.
3. Under **Built-in Theme Visibility**, untick any theme you want to hide from
   everyone's theme gallery.
4. Manage your own **Organization Themes**, then click **Save Settings**.

**Branding**

Upload a **Favicon** (.ico, .png or .svg, square, 32×32 to 512×512 px, up to
256 KB), a **Small Logo** (.png or .svg, up to 1000 px wide, 500 KB) and a **Full
Logo** (.png or .svg, up to 2000 px wide, 1 MB), give each **Alt text**, set the
**Organization Display Name**, and click **Save Branding**.

## API keys

**API Configuration** ([open](app:/settings/api)) lists the tenant's **API keys** —
programmatic keys for calling the Media Lake API, each with its own scoped
permissions.

1. Click **Create key**.
2. Enter a **Name** (at least 3 characters) and an **Expiry date** (required).
3. List the **Allowed actions**, comma-separated (for example `assets:read`). At
   least one is required.
4. Optionally limit the key with **Allowed resources**, an **IP allowlist** of IPs
   or CIDR ranges, and a rate limit (**Requests per minute** and **Burst**).
5. Click **Create key**, then copy the secret from **Copy your API key now**. It
   is shown only once and cannot be retrieved again.

Each key shows its status (**Active**, **Expired**, **Revoked**), its expiry and
how many actions it allows. From its menu:

- **Rotate** issues a new secret. Set a **Grace period (hours)** from 0 to 168 to
  keep the old secret working while you switch over; leave it blank to revoke the
  old one immediately.
- **Revoke** stops the key at once. Anything using it loses access, and this
  cannot be undone.

You need API key read access to see the page, create access for **Create key**,
and manage access for **Rotate** and **Revoke**.

A platform administrator can turn **API Keys** off for your tenant. New keys are
then blocked and the tenant's existing keys stop working within about a minute.
The API Configuration entry disappears from the menu; if you open the page
directly it shows a notice, with no **Create key** and no **Rotate**. You can
still see the list and **Revoke** keys. A key that would read **Active** reads
**Turned off** instead, because it no longer works.

## Search profiles and providers

**Search Profiles** ([open](app:/settings/search)) decides how search works for
this tenant. The page needs tenant configuration access.

### Search profiles

A profile configures which fields search targets and which facets and sorts
people see. A default profile is seeded on deployment; one profile is always the
**Tenant default**.

1. Click **New Profile** (or **Edit** from a profile's **More actions** menu).
2. Choose **Searchable fields** — free text is matched against them, and the first
   is boosted highest — plus **Facets** (filters shown beside results) and **Sort
   options**.
3. Review **Retrieval**. Keyword search runs today. A *Hybrid* profile publishes
   as **Published (degraded)**: its keyword half runs and the semantic half is
   named as unavailable. A *Semantic only* profile is **Blocked** at publish.
4. Save, then **Validate** and **Publish**. **Coverage** shows, per projection,
   which fields are bound and which are not.
5. Use **Make default** to make it the tenant default.

Filter the list by status (Draft, Validating, Published, Published (degraded),
Blocked, Archived) and sort by name. **Archive** and **Delete** are in the same
menu; the tenant default cannot be archived or deleted.

### Search providers

Above the profiles, **Search providers** lets you add one Amazon Bedrock managed
knowledge base for the tenant. Media Lake creates it, points it at the tenant's
viewing proxies, and starts the first sync. Natural-language queries can then
find moments in video and audio and matching images.

Click **Add search provider**, name it, and choose the audio and video
segmentation (dynamic or fixed, 1–30 seconds). Segmentation cannot be changed
after creation. The provider moves through **Provisioning**, **First sync** and
**Ready**; **Sync now** re-indexes. Once it is ready, turn on **Search through the
tenant's knowledge base** in a search profile to use it.

## Entity views

**Entity views** (`/settings/entity-views`) has no lane entry; open it
directly. It lists one row per entity type with its view's **Status**, **Source**,
what **Consumers see** and any **Flags**. Filter by **All**, **Drafts**,
**Published**, **Needs attention** or **Archived**.

Select a row to manage it: **Create with the wizard** or **Guided creation** for a
type with no view, **Edit draft**, **Roll back** to a previous version, or
**Archive** — which sends readers back to the platform default and keeps the
version history. When the source template has a newer release, **Re-adopt** it or
**Keep my version**. Schema and entity types themselves are covered in
[Entities and schema](15-entities-and-schema.md).

## Your own profile

Open the user menu and choose **Profile** ([open](app:/me)). Here you can edit
your **Display Name**, **Change Password**, see **Account Security**, your
**Statistics**, and the **Teams** and **Permission Sets** you inherit, set
**Quick Settings** (theme, language, mode), review search history, choose which
notifications you get, and adjust your appearance.

The bell in the top bar opens your notifications. **Clear All** empties the list
at once and shows **Undo** for a few seconds; nothing is deleted until that
message closes, and notifications that arrive in the meantime are kept.

## Tips

- Set the default theme and branding before you invite people, so their first
  sign-in already looks right.
- Give each integration that calls Media Lake its own API key with only the
  actions it needs, and an expiry date you will actually notice.
- Keep a published keyword profile as the tenant default while you experiment
  with a hybrid one.

## When it goes wrong

- **An old Branding link opened Appearance** — `/settings/branding` now opens
  **Appearance → Branding**, where branding is edited. Only tenant
  administrators see that tab.
- **I don't see the Themes and Branding tabs** — you are not a tenant
  administrator; you can still pick your own theme and mode.
- **I lost an API key's secret** — it cannot be shown again. **Rotate** the key
  (with a grace period if something still uses it) and store the new secret.
- **Grace period must be between 0 and 168 hours** — leave it blank to revoke the
  old secret immediately instead.
- **A profile is Blocked at publish** — it asks for semantic-only retrieval,
  which cannot run yet. Add keyword fields or switch retrieval to Keyword.
- **Could not load search profiles** — the read failed; reload the page. If
  instead you see an access message, you lack tenant configuration access.
- **Add search provider is unavailable** — a tenant has at most one knowledge
  base (delete the existing provider to add another), and the embedding model
  must be offered in your Region.
- **You cannot edit entity pages** — you can read entity pages but not author
  them. Ask an administrator for entity-view authoring access.

See also [Troubleshooting](24-troubleshooting.md).
