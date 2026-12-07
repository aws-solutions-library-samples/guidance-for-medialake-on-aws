---
type: Runbook
title: Removing Media Lake derived asset sources from a TAMS store
description: How a store owner finds and deletes the Sources and Flows a Media Lake deployment created for its derived assets when the TAMS connector that wrote them is gone, by their medialake.* tags.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-06T22:00:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-06T22:00:00+00:00'
sources:
- id: tams-connector-readme
  title: TAMS connector README
  resource: ../../extensions/connectors/tams/README.md
provenance:
  extracted:
  - Every Source and Flow the TAMS 1.0.0 worker creates carries medialake.asset_id, medialake.tenant_id, medialake.deployment, medialake.connector_id, medialake.origin_source_id, medialake.origin_flow_id, medialake.origin_label, medialake.cut_start, medialake.cut_end, medialake.role and flow_status.
  - forget_cut deletes the copy's top Flow first, then its member Flows, and only Flows whose medialake.asset_id and medialake.deployment match.
  - Store copies reference the origin's media objects; deleting a copy's Flows never deletes an object another Flow still references.
---
# Removing Media Lake derived asset sources from a TAMS store

A TAMS connector with **Create TAMS sources for derived assets** on gives each
derived asset it cuts its own Source and Flows in the store
(`cut_store`). Media Lake deletes them itself when the
derived asset is permanently deleted, through the connector's worker (`forget_cut`). It cannot
do that when the connector is gone:

- the connector was deleted (its worker and write integration with it);
- the connector was deleted and recreated for the same store: the new connector does not adopt
  the old one's derived assets, so their copies are never cleaned up at purge;
- the deployment itself was torn down.

The copies stay in the store until the store owner removes them. This runbook is for that
person, with a credential for the store.

## What to look for

Every Source and Flow Media Lake created carries these tags:

| Tag | Value |
|---|---|
| `medialake.deployment` | the deployment that wrote it, `{resource_prefix}-{environment}` (for example `ml2-prod`) |
| `medialake.connector_id` | the TAMS connector that wrote it |
| `medialake.tenant_id` | the tenant (opaque id) |
| `medialake.asset_id` | the derived asset in Media Lake |
| `medialake.role` | `cut` on the top Source and Flow, `member` on the video and audio ones |
| `medialake.origin_source_id`, `medialake.origin_flow_id`, `medialake.origin_label` | the live source it was cut from |
| `medialake.cut_start`, `medialake.cut_end` | the cut's range, TAMS timestamps |

The tags are what identify a copy: Media Lake never adds them to a Source or Flow it did not
create. A Source made by another tool has no `medialake.*` tags.

## Before you start

- **Credential.** An app client with the store's `tams-api/read` and `tams-api/delete` scopes
  (the store's flow delete requests accept `delete` or `admin`). Get a token for it and keep it
  in an environment variable, never in a file you commit.
- **Narrow by connector, not only by deployment,** when the deployment is still running: its
  other TAMS connectors' copies carry the same `medialake.deployment` and are still in use.
- **Media is kept.** A copy's segments reference the live source's media objects. Deleting the
  copy's Flows removes its segments, and the store deletes an object only when no remaining
  segment references it, so the live source keeps its media. Objects that only the copy still
  referenced (the origin's own segments were removed by retention) are deleted with it.

## Steps

```bash
STORE='https://<store-api-host>/<api-version>'
DEPLOYMENT='<prefix>-<environment>'
CONNECTOR='<connector-id>'

# 1. The copies' Flows: the cut Flows first, then their members.
curl -s --max-time 30 -H "Authorization: Bearer $TOKEN" \
  "$STORE/flows?tag.medialake.deployment=$DEPLOYMENT&tag.medialake.connector_id=$CONNECTOR&tag.medialake.role=cut&limit=300" \
  | jq -r '.[] | [.id, .tags["medialake.asset_id"], .label] | @tsv'
curl -s --max-time 30 -H "Authorization: Bearer $TOKEN" \
  "$STORE/flows?tag.medialake.deployment=$DEPLOYMENT&tag.medialake.connector_id=$CONNECTOR&tag.medialake.role=member&limit=300" \
  | jq -r '.[] | [.id, .tags["medialake.asset_id"]] | @tsv'
```

Follow the `Link: <…>; rel="next"` header for more than one page. Check the list before
deleting anything: every Flow should name an asset id you mean to remove.

```bash
# 2. Delete each cut Flow, then each member Flow. 204: gone. 202: the store started a
#    delete request; its id is in the answer's Location header and body.
curl -s --max-time 30 -X DELETE -D - -H "Authorization: Bearer $TOKEN" "$STORE/flows/<flow-id>"

# 3. Follow each delete request until its status is done.
curl -s --max-time 30 -H "Authorization: Bearer $TOKEN" "$STORE/flow-delete-requests/<request-id>"

# 4. Confirm the Sources went with their last Flow (an empty list).
curl -s --max-time 30 -H "Authorization: Bearer $TOKEN" \
  "$STORE/sources?tag.medialake.deployment=$DEPLOYMENT&tag.medialake.connector_id=$CONNECTOR"
```

Delete the cut Flows before their members: a member Flow that a cut Flow still collects is
part of that cut's collection.

## While the deployment still runs

If the derived assets still exist in Media Lake, prefer Media Lake's own lifecycle: a derived
asset moved to the trash and purged has its copy deleted by the connector that wrote it
(`forget_cut`). Deleting a copy by hand while its asset still exists leaves the asset pointing
at a Source the store no longer has, and it stops playing. Turning the option off on the
connector stops new copies but deletes nothing.

## Related

- [Connectors domain: creating sources for derived assets](../domains/connectors/overview.md)
- Design: writing live-source hour cuts back to the TAMS store
