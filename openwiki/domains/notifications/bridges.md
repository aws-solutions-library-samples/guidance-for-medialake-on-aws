---
type: Domain Topic
title: Notifications bridges
description: How the bridge functions consume events from other services, decide who to notify, and hand each notification to the delivery path.
status: draft
owners:
- media-platform
sources:
- id: bridge-common
  title: backend/src/notifications/bridge_common.py
  resource: ../../../backend/src/notifications/bridge_common.py
- id: pipeline-bridge
  title: backend/src/notifications/pipeline_bridge_handler.py
  resource: ../../../backend/src/notifications/pipeline_bridge_handler.py
- id: agent-execution-bridge
  title: backend/src/notifications/agent_execution_bridge_handler.py
  resource: ../../../backend/src/notifications/agent_execution_bridge_handler.py
- id: agent-interrupt-decision
  title: backend/src/notifications/agent_interrupt_decision.py
  resource: ../../../backend/src/notifications/agent_interrupt_decision.py
- id: downloads-bridge
  title: backend/src/notifications/downloads_bridge_handler.py
  resource: ../../../backend/src/notifications/downloads_bridge_handler.py
- id: reviews-bridge
  title: backend/src/notifications/reviews_bridge_handler.py
  resource: ../../../backend/src/notifications/reviews_bridge_handler.py
- id: entity-views-bridge
  title: backend/src/notifications/entity_views_bridge_handler.py
  resource: ../../../backend/src/notifications/entity_views_bridge_handler.py
- id: comment-mention-bridge
  title: backend/src/notifications/comment_mention_bridge_handler.py
  resource: ../../../backend/src/notifications/comment_mention_bridge_handler.py
- id: collection-grants-bridge
  title: backend/src/notifications/collection_grants_bridge_handler.py
  resource: ../../../backend/src/notifications/collection_grants_bridge_handler.py
- id: integration-authorization-bridge
  title: backend/src/notifications/integration_authorization_bridge_handler.py
  resource: ../../../backend/src/notifications/integration_authorization_bridge_handler.py
- id: notifications-stack
  title: infra/stacks/notifications_stack.py
  resource: ../../../infra/stacks/notifications_stack.py
- id: buffered-subscription
  title: infra/constructs/data/buffered_subscription.py
  resource: ../../../infra/constructs/data/buffered_subscription.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Notifications bridges

## Overview

A bridge is a Lambda function that turns events from one source into notifications. The service attaches the bridge functions to the central event bus through buffered
subscriptions, listed below. The agent-execution function receives two subscriptions, one for execution events
and one for agent interrupts. Each bridge decides the recipients, builds the title, body, link and
metadata, and calls `delivery.deliver` in process once per recipient. No event on the bus asks the
service to create a notification; the bridges are the only event-driven writers.

All bridge functions are packaged from `backend/src/notifications`, run on Python 3.13 on ARM
with 256 MB of memory and a 60-second timeout, and have tracing enabled.

## Rules and behaviour

### Subscriptions

| Subscription (queue name suffix) | Function | Source | Detail types |
|---|---|---|---|
| `notification-pipeline-bridge` | Pipeline bridge | `media-lake.pipelines` | `PipelineCreated`, `PipelineDeployed`, `PipelineDeploymentFailed`, `TriggerRejected` |
| `notification-agent-execution-bridge` | Agent-execution bridge | `media-lake.pipelines` | `ExecutionCompleted`, `ExecutionFailed` |
| `notification-agent-interrupt-bridge` | Agent-execution bridge | `media-lake.agents` | `AgentInterruptOpened` |
| `notification-downloads-bridge` | Downloads bridge | `media-lake.assets` | `DownloadRestoreStarted`, `DownloadReady`, `DownloadFailed`, `ArchiveRetrievalCompleted`, `StorageTierChanged`, `StorageTierRequestFailed`, `StorageTierBulkCompleted` |
| `notification-reviews-bridge` | Reviews bridge | `media-lake.reviews` | `ReviewAssigned`, `ReviewQueued`, `ReviewDecisionSubmitted`, `ReviewChangesRequested`, `ReviewSlaBreached`, `ReviewResubmitted`, `CommentCreated` |
| `notification-entity-views-bridge` | Entity-views bridge | `media-lake.entities` | `EntityViewPublished`, `EntityViewRolledBack` |
| `notification-comment-mention-bridge` | Comment-mention bridge | `media-lake.comments` | `CommentCreated` |
| `notification-collection-grants-bridge` | Collection-grants bridge | `media-lake.collections` | `CollectionGranted` |
| `notification-integration-authorization-bridge` | Integration-authorization bridge | `media-lake.connectors` | `IntegrationReconnectRequired` |

Each subscription is a `BufferedSubscription`: an EventBridge rule, or an EventsV2 subscriber in a
Region that has EventsV2, delivers to a managed SQS queue, and the bridge function reads the queue
with partial-batch reporting. Queue names are `{prefix}-{environment}-{suffix}`, and the
dead-letter queue adds `-dlq`. The event pattern for each row is the source and detail types in
the table. See [events](events.md) for the contracts.

### Common processing

`bridge_common.py` wraps every bridge:

- A record is a direct EventBridge envelope, a record of an SQS batch whose body is the JSON
  envelope, or a bare detail with a `detail-type`.
- The source event identity is `deduplication_id(source, detail-type, detail.event_id)`, a SHA-256
  of the three values. The identity does not use the envelope identifier, because the same event
  carries different envelope identifiers on the EventsV2 bus and on the classic bus behind it.
  When the detail has no `event_id`, the identity falls back to the envelope `id`.
- The source event time is the envelope `time`, falling back to `detail.timestamp`. It becomes the
  notification's timestamp, so retries produce the same sort key.
- A record is refused, not retried, when its body is not JSON, when it has no `detail-type`, when it has neither an event identifier nor an envelope identifier, or when it has no
  time. The function counts `BridgeRecordsRefused`.
  When `detail` is missing or not an object, the envelope itself is the detail.
- An exception from a bridge fails only that record. A record that arrived through SQS is reported
  in `batchItemFailures` and counted as `BridgeRecordsRetried`. A direct invocation re-raises, so
  the Lambda retry applies.
- Delivery to one recipient is a call to `delivery.deliver`. A filtered, duplicate or delivered
  outcome all count as handled. A transient persistence error propagates and retries the source
  record; recipients already delivered are duplicates on the retry and change nothing.
- A bridge skips an event with no `tenant_id`, with a log entry and no error.
- `publish_notification_request` does not publish to the bus. It builds a `NotificationRequest`,
  adds `correlation_id` to the metadata and calls `delivery.deliver` in process. It accepts
  `bus_name` and `client` parameters and ignores them.

### Pipeline bridge

The bridge converts snake-case and camel-case detail keys to snake case before it reads them. The
link of every notification is `/workflows/canvas/{pipelineId}`.

| Detail type | Type and priority | Title | Subscription topic |
|---|---|---|---|
| `PipelineCreated` | `job_started`, `low` | `Pipeline created` for the creator, `New pipeline created` for subscribers | `pipeline.created` |
| `PipelineDeployed` | `job_completed`, `normal` | `Pipeline deployed` | `pipeline.deployed` |
| `PipelineDeploymentFailed` | `job_failed`, `high` | `Pipeline deployment failed` | `pipeline.failed` |
| `TriggerRejected` | `job_failed`, `high` | `Pipeline run did not start` | `pipeline.failed` |

- The recipients are the creator followed by every subscriber of the topic in the tenant, without
  duplicates. The creator is `created_by`, `deployed_by`, `failed_by` or `owner_id` according to
  the detail type, and counts only when `creator_principal_type` is `user` or absent. A pipeline
  created by a service or an API key notifies only the subscribers.
- A `TriggerRejected` event notifies only when the start was automated. A `trigger_source`
  beginning with `media-lake.pipelines/PipelineTriggerRequested` or `media-lake.webhooks/` is
  interactive and produces nothing, because the caller already received an answer.
- The body of `TriggerRejected` names the trigger (`its schedule` for `aws.events/` and
  `aws.scheduler/` sources, `a connector event` for `media-lake.connectors/` sources, otherwise
  `a platform event`) and a reason for the codes `envelope_invalid`,
  `segment_row_fanout_exceeded`, `hop_limit_exceeded` and `throttle_exhausted`. Any other code
  reads `it could not start`.
- The type `job_started` is not stored in the inbox (see [delivery](delivery.md#routing-by-type)),
  so a `PipelineCreated` notification reaches only a connected browser as a realtime message and
  is never listed in the inbox.

### Agent-execution bridge

`ExecutionCompleted` and `ExecutionFailed` notify one recipient: `initiator_user_id`. An event
without an initiator, such as a run started by a schedule or an event, produces nothing.

| Detail type | Type and priority | Title |
|---|---|---|
| `ExecutionCompleted` | `job_completed`, `normal` | `Workflow finished` |
| `ExecutionFailed` | `job_failed`, `high` | `Workflow failed`, with the error message in the body |

The link is `/workflows/executions?executionId={executionId}`, or `/workflows/executions` when the
event has no execution identifier.

`AgentInterruptOpened` notifies the approvers of a paused agent run:

- An interrupt is notified only when its `root_run_kind` is `task` or `external`. A chat-rooted
  interrupt, an event without `root_run_kind`, and a relayed interrupt (one with `relayed_from`)
  notify nobody.
- The approver is one user (`approver.user_id`) or a list of teams (`approver.team_ids`). Each team
  expands to its members through the Teams API when `PLATFORM_API_BASE_URL` is configured. A failed
  lookup drops that team, logs the error and counts `AgentInterruptMemberLookupErrors`; it does
  not fail the record. The stack sets `PLATFORM_API_BASE_URL` and grants `execute-api:Invoke` only
  on the comment-mention bridge, so in the deployed configuration the lookup returns no members
  for the agent-execution bridge, and an approver given only as `team_ids` produces no
  notification and no error count.
- The recipients are de-duplicated in first-seen order and capped at 50. When members are dropped,
  the metadata carries `notify_truncated: true` and the function counts
  `AgentInterruptNotifyTruncated`.
- Each recipient receives an `approval_requested` notification of priority `high`, titled `Your
  approval is needed`, linked to `{UI_BASE_URL}/interrupts/{interruptId}`. The link has no token
  or query string.
- The source event identity is `agent-interrupt:{interruptId}` and the group key is
  `agent-interrupt:{interruptId}:{recipientId}`, so a republished interrupt produces one
  notification per approver.

### Downloads bridge

The bridge notifies the user who requested the work, and only that user.

| Detail type | Recipient field | Type and priority | Title |
|---|---|---|---|
| `DownloadRestoreStarted` | `owner_user_id` | `download_restore_started`, `normal` | `Restoring archived files`, with the file count, retrieval tier and estimated window |
| `DownloadReady` | `owner_user_id` | `job_completed`, `normal` | `Download ready`, with the file count and size |
| `DownloadFailed` | `owner_user_id` | `job_failed`, `high` | `Download failed`, with the error message |
| `ArchiveRetrievalCompleted` | `requested_by` | `job_completed`, `normal` | `File retrieved`, with the expiry of the readable copy |
| `StorageTierChanged` | `requested_by` | `job_completed`, `low` | `Storage tier changed` |
| `StorageTierRequestFailed` | `requested_by` | `job_failed`, `high` | `Storage retrieval failed` for a retrieval and `Storage storage change failed` for any other request kind |
| `StorageTierBulkCompleted` | `requested_by` | `job_completed`, `normal` | `Bulk storage change finished`, with the moved, stalled and refused or failed counts |

- A download notification links to `/?activity={jobId}`, which opens the Activity panel on that
  job. The group key is `download:{jobId}`. A `DownloadReady` notification carries two actions,
  `Download` (`/?download={jobId}`) and `View in Activity`; the others carry `View in Activity`.
  No notification carries a download URL, because the web application creates a fresh URL when the
  user starts the download.
- A storage notification links to `/assets/{assetId}`, or to `/?activity={requestId}` when the
  event names no asset. Its group key is `storage:{requestId}`, where the request identifier is
  `request_id` or `bulk_id`, and it carries a `View` action.
- The bridge skips an event that lacks the tenant, the recipient or the job or request identifier.
  It skips a download event whose detail type it does not handle, with a warning.

### Reviews bridge

The recipients ride on the event. A recipient beginning with `service:` has no inbox and is
skipped. Team members of a queue are not expanded: the event lists only the queue's user members.

| Detail type | Recipients | Type and priority | Title |
|---|---|---|---|
| `ReviewAssigned` | Each assignee | `approval_requested`, `normal` | `Review assigned to you` |
| `ReviewQueued` | Each user in `notify_user_ids` | `approval_requested`, `normal` | `Review waiting in your queue` |
| `ReviewDecisionSubmitted` | The requester | `approval_granted`, `normal` for `approve` or a `partially_approved` status; `approval_rejected`, `high` for `reject` | `Review approved`, `Review partially approved` or `Review rejected` |
| `ReviewChangesRequested` | The requester | `approval_rejected`, `high` | `Changes requested`, with the reviewer's notes |
| `ReviewSlaBreached` | The requester | `system_announcement`, `high` | `Review overdue`, or `Review has nobody to pick it up` when the event sets `needs_staffing` |
| `ReviewResubmitted` | Each assignee | `approval_requested`, `normal` | `Review resubmitted` |
| `CommentCreated` | Each mentioned user | `comment_mention`, `normal` | `You were mentioned` |

- A `request_changes` decision produces nothing from `ReviewDecisionSubmitted`, because
  `ReviewChangesRequested` is the channel for it.
- Mentions are de-duplicated in first-seen order and capped at 50. The event carries no author, so
  the bridge cannot exclude the commenter.
- The link is `/review/{reviewId}`, and the metadata carries the review identifier and the detail
  type.

### Entity-views bridge

The bridge tells the author of a view that another version replaced it. The producer places
`superseded_author` on the event only when a publish replaced an active view, and omits it for
publishes by the platform itself, so the key is the whole condition.

- The recipient is `superseded_author` when it is a string.
- A principal beginning with `service:`, and the platform actors `system-installer`,
  `templates-service` and `pipeline-hydration`, have no inbox.
- The author is not notified of their own change. The actor is `acting_user`, falling back to
  `performed_by`.
- The notification has type `entity_view_superseded`, priority `normal` and the title
  `Your {entityTypeId} view was superseded`, or `was rolled back` for `EntityViewRolledBack`. The
  body names both versions. The link is `/settings/entity-views?type={entityTypeId}`, and the group
  key is `entity-view-superseded:{entityTypeId}`.

### Comment-mention bridge

- The recipients are the `user` mentions of the comment and the members of each `team` mention,
  without duplicates and without `author_id`. Team expansion needs `PLATFORM_API_BASE_URL`; without
  it a team mention yields no recipients.
- Each recipient receives a `comment_mention` notification of priority `normal`, titled `You were
  mentioned in a comment`. The group key is `comment-mention:{commentId}:{recipientId}`.
- The link depends on the subject. An asset subject links to `/assets/{assetId}?comment={commentId}`.
  An asset-segment subject links to the owning asset with a `seg` parameter for the extent. An
  entity subject links to `/metadata/entities/{entityId}?comment={commentId}`. Any other subject, or
  a subject without its identifier, produces a notification with no link.

### Collection-grants bridge

- The event names one grantee. A `user` grantee is the single recipient. A `team` grantee expands
  to its members through the Teams API, with duplicates removed, sorted by user identifier and
  capped at 200 so a retried record notifies the same people. Truncation is logged and counted in
  `CollectionGrantRecipientsTruncated`. A team that cannot be resolved yields no recipients and
  does not fail the record. Without `PLATFORM_API_BASE_URL` a team grant yields no recipients.
- The actor (`granted_by`) is never a recipient, whether named directly or as a team member. Any
  other grantee kind is ignored. A tenant-wide grant emits no event, so nobody is notified.
- `CollectionGrantRevoked` is not consumed: the subscription matches only `CollectionGranted`, and
  a revocation produces no notification.
- Each recipient receives a `collection_granted` notification of priority `normal`, titled `You
  were given access to a collection`, whose body names the collection and the level. The link is
  `/collections/{collectionId}` and the group key is `collection-grant:{collectionId}:{recipientId}`.
  The type is persisted and shown in the notification centre without a toast, and a user can mute
  it in their preferences, which delivery applies.
- Idempotency is the common one: the notification identifier derives from the platform `event_id`
  and the recipient, so a relayed duplicate or a retried record creates nothing twice.
- The bridge counts `CollectionGrantsBridged`.

### Integration-authorization bridge

The bridge tells a tenant's administrators that an OAuth integration lost its sign-in. The
connectors worker publishes `IntegrationReconnectRequired` once per `IntegrationAuthorizationLost`,
after it has marked the connectors that use the integration, and puts those connectors on the
event (the worker is the one place that knows them). See
[connector health](../connectors/health.md#integration-authorization).

- The recipients are the tenant's active administrators: the members who hold `*:*` by role, team
  or direct grant. The bridge reads them from `GET /permissions/tenant-admins`, signed as
  `NotificationsService`, and does not read the Users, Permissions or Teams tables. The ids are
  de-duplicated and sorted, and at most 50 are notified (`IntegrationAuthorizationRecipientsCapped`
  counts a cut). A tenant with no active administrator notifies nobody
  (`IntegrationAuthorizationNoAdmins`).
- Each recipient receives an `integration_authorization_lost` notification of priority `high`
  (so a toast), titled `Sign-in lost for {integration name}`, falling back to the integration id.
  The body names the provider and the signed-in account when the event carries them, and the
  connectors: up to five names, then `and N more`, with the true count from `connector_count`. An
  integration no connector uses says so. The body states that the connectors stop working once the
  current access token expires.
- The link, and a single `Reconnect` action, go to `/workflows/integrations?integration={id}`,
  which opens that integration's detail, where the sign-in is redone. The group key is `integration-authorization-lost:{integrationId}`. The metadata holds the
  integration id and name, the provider, the reason and the connector count, and no secret.
- One notice per loss. The refresh worker publishes the loss once and the integration then leaves
  the refresh schedule, so repeated refresh attempts publish nothing. The notice's `event_id` is
  `reconnect:` plus the loss event's id, so a redelivery has the same notification identity and
  [delivery](delivery.md) writes it once. After a new sign-in, the next loss is a new event and
  notifies again.

## Interfaces

- Events: each row of the subscription table; see [events](events.md).
- Delivery: `delivery.deliver` ([delivery](delivery.md)).
- Records: reads `SUB#` rows of the notifications table through `TypeIndex` (pipeline bridge
  only); writes follow [delivery](delivery.md).
- Teams API: `GET` `/teams/{teamId}/members`, signed as `NotificationsService`, used by the
  comment-mention and collection-grants bridges, the integration-authorization bridge, and by the agent-execution bridge where `PLATFORM_API_BASE_URL` is set.
- Permissions API: `GET` `/permissions/tenant-admins`, signed as `NotificationsService`, used by the
  integration-authorization bridge. The service identity `notifications-service` holds
  `teams.members:list` and `permissions:list`, and nothing else.

## Errors

| Condition | Result |
|---|---|
| `EVENT_BUS_NAME` is empty | The function raises `RuntimeError` on every invocation. |
| The record is not JSON, lacks `detail-type`, or lacks an event identifier or a time | The record is refused and counted in `BridgeRecordsRefused`; it is not retried. |
| A tenant or recipient identifier contains `#` or whitespace, or exceeds 256 characters | The request model rejects it. The exception fails the record, which retries until it is dead-lettered. |
| DynamoDB throttles or fails during delivery | The record retries. |
| A team lookup fails | The team is dropped and the record continues. |
| The administrator lookup fails (no base URL, a refused or failed call, an unreadable answer) | The integration-authorization bridge raises `BridgePublishError`, so the record retries until it is dead-lettered. A failure is never read as "no administrators". |

## Limits

| Limit | Value |
|---|---|
| Records per invocation | 10 |
| Deliveries of a record before it moves to the dead-letter queue | 5 |
| Main queue retention | 4 days |
| Queue visibility timeout | 360 seconds, six times the function timeout |
| EventBridge rule delivery to the queue (classic path) | Up to 185 retries over 24 hours |
| Approver recipients of one interrupt | 50 |
| Mentioned recipients of one review comment | 50 |
| Administrator recipients of one integration loss | 50 |
| Connector names in one reconnect notice | 5 shown, 50 carried on the event |

## Related

- [Delivery](delivery.md)
- [Events](events.md)
- [Overview](overview.md)
- [Pipelines](../pipelines/overview.md)
- [Reviews](../reviews/overview.md)
- [Entities](../entities/overview.md)
- [Assets](../assets/overview.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
