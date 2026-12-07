---
part: admin
---

# Users, teams and permissions

**You want to:** add people to the workspace, give them the right access, and find
out later who changed what.

Access in Media Lake is built from three things:

- a **permission set** is a named list of allowed actions on resources (for
  example *Assets: Read*, *Pipelines: Execute*);
- a **team** groups people and carries one or more permission sets;
- a **user** gets their access from the teams they belong to, plus any permission
  set assigned to them directly.

There are no separate roles to manage — permission sets replaced them. All of this
lives under **Settings → Access**: **Users**, **Teams**, **Permissions** and
**Activity**. Each entry appears only if you hold the matching permission.

## How access adds up

Permission sets only grant. A set cannot deny anything; Media Lake rejects deny
entries when a set is saved. Everything starts from *no access*, and a person can
do exactly what at least one of their sets allows — the union of all of them.

So to take something away, remove the person from the team (or the set from the
team, or the action from the set). Adding another set never reduces access.

Each person can see what they inherit on their own **Profile** (user menu): the
**Teams** they belong to and the **Permission Sets** inherited from those teams.

## Invite a person

1. Open **Settings → Users** ([open](app:/settings/users)) and click **Create
   User**. You need the invite permission on users to see the button.
2. Pick a **Team**. This is where their baseline access comes from; it defaults
   to *Viewers*. Choosing **No team (no access)** creates an account that can do
   nothing until you add it to a team.
3. Enter their **Email** (required) and, optionally, **First Name** and **Last
   Name**.
4. Click **Create User**. The account is created and the invitation is emailed in
   the same step — there is no separate invitations list.

Platform administrators also see a **Tenant** picker, to create the user in a
specific tenant.

New users show as **Pending** until they accept. Other statuses are **Enabled**,
**Disabled** and **Reset required**.

## Manage users

Search by name or email and filter by **Status**. Each row's actions are:

- **Resend Invitation** (pending users) — re-sends the invitation with a new
  temporary password; the previous one stops working.
- **Reset Password** — sends a password reset email.
- **Disable User** / **Enable User** — switch the account off without deleting
  it, and back on.
- **Delete user** — permanent.

Select several rows to **Enable**, **Disable** or **Delete** them together. Bulk
delete also removes their team memberships, profiles and settings. Changing the
filters clears the selection, so you never act on rows you can no longer see.

## Organize people into teams

Open **Settings → Teams** ([open](app:/settings/teams)).

1. Click **Create Team**, give it a name, description, department and
   **Visibility** (**Public** or **Private**). You are added as a member
   automatically.
2. Open the team. Under **Members**, click **Add Member** and choose a user.
3. Under **Permission Sets**, click **Add Permission Set** and pick one. Every
   member gets it.
4. Under **Team Admins**, click **Add Team Admin** to let someone manage this
   team's members. Team admins are managed by tenant admins.

Deleting a team can be undone for 90 days. Switch on **Show deleted** to find a
deleted team again.

## Build permission sets

Open **Settings → Permissions** ([open](app:/settings/permissions)). The page has
two tabs: **List** and **Compare**.

### Create a set

1. Click **Create Permission Set**. Give it a name and description. Use **Copy
   from** to start from an existing set rather than from nothing.
2. Open the set. The matrix lists resources in groups — **Content Management**,
   **Collaboration**, **Workflow & Processing**, **External Connectors**,
   **Security & Access**, **Platform Configuration**, **AI & Intelligence** — with
   their actions grouped by category (CRUD, Lifecycle, Execution, Membership,
   Admin, Content, Connector, Audit).
3. Tick the actions to allow. **Full** grants every action on a resource; the
   group toggle grants a whole group. Use **Search permissions...** to find one
   action. The header counts your unsaved changes.
4. Save. Then assign the set: **Team Assignments** gives it to a team, **User
   Assignments** to individual people.

**Effective Permissions** lists everything the set grants, grouped by resource.

### System sets

Sets marked **System** are managed by Media Lake and cannot be modified, archived
or deleted from a tenant. A platform administrator can edit one, and the change
applies platform-wide. A set that grants the global wildcard (`*:*`) shows **Full
access** — every resource and action — and the toggles below it are not needed.

### Compare sets

On **Compare**, pick two or more sets under **Select Permission Sets to
Compare**. Each category gets its own tab; every cell shows ✓ or — for granted or
not, and its colour shows where a set differs from the first one you picked.

### Archive, restore, delete

From a row's menu you can **Copy**, **Archive**, **Restore** and **Delete** a set.
Archiving a set takes its permissions away from every team using it; switch on
**Show archived** to see and restore archived sets. A set still used by a team
cannot be deleted.

## Review activity

Open **Settings → Activity** ([open](app:/settings/activity)). The **Audit Log**
shows security-relevant events and administrative actions with their
**Timestamp**, **Event**, **Actor** and **Severity** (Info, Warning, Critical).

Filter by **Severity**, **Actor** (a user or service identifier), **Event type**
(for example `TenantUpdated`) and a date range, then click **Apply filters**.
Expand a row for the event detail; **Load more** pages further back. Events with
no user show the actor as **System**.

Platform administrators also get **Show events across all tenants**.

## Tips

- Model teams on how people work (editors, reviewers, freelancers), not on
  individuals. Adding a person to a team is then the only step to onboard them.
- Copy a system set and trim it, rather than building a set from nothing.
- Before granting something new, use **Compare** against an existing set to see
  what else would change.

## When it goes wrong

- **User created, but could not be added to: …** — the account exists but the
  team assignment failed, so they may have no access. Add them to a team from
  the team's **Members**.
- **A new user has no access** — they were created with **No team
  (no access)**, or their only team has no permission sets.
- **Team created, but adding you as a member failed** — add yourself to the team
  manually to get its access.
- **Cannot delete: N teams are using this permission set** — remove the set from
  those teams first, or archive it instead.
- **Version Conflict** — someone else saved the permission set while you were
  editing. Refresh to load the latest version and redo your change.
- **Editing a system permission set requires platform authority** — copy the set
  and edit the copy.
- **This set grants platform authority** — only someone who already holds
  platform authority can assign it.
- **A menu entry is missing** — each Access page appears only for people with the
  matching read permission, so the person needs a set that grants it.

See also [Workspace settings](22-workspace-settings.md) and
[Troubleshooting](24-troubleshooting.md).
