# Send Notification

Sends an in-app message to people and teams as the pipeline. "Tell the review team when a
batch is archived" or "tell me when my upload is processed" becomes a step.

The node makes one `POST /notifications/send` call per step **as the `pipeline-node`
service identity**. The message type is `pipeline_message`, so each person can turn pipeline
messages off in their own preferences; they show up under `filtered`.

## Who gets it

- `users`: user ids.
- `teams`: team ids. The Notifications Service expands each team to its members and sends
  once per person, however many lists name them. **An unknown team id adds nobody and raises
  no error**: a typo looks like success with fewer people reached. Check `counts`.
- `notify_run_starter`: also the person who started the run. When an event started it
  (a schedule, an upload) there is no such person: the node skips it and says
  `run_starter: skipped_no_starter` on its output. If nobody else is named, the step fails
  with that reason and is not retried.

Each person gets one outcome: `delivered`, `filtered` (they turned pipeline messages off) or
`not_found` (no such user, an inactive member, or another tenant).

## Recipient limit

The most people one step may reach is the tenant setting
`pipelineMaxNotificationRecipients` (default 50, at most 200), changed with
`PATCH /tenants/{id}/settings`. `max_recipients` can only lower it. The count is taken
after teams are expanded, so the service checks it: over the limit the step fails
(`RECIPIENT_LIMIT_EXCEEDED`), is not retried, and nobody got the message. If the tenant
setting cannot be read, the step fails and nothing is sent.

## Link

`action_url` must be an in-app path that starts with one `/`, such as `/assets/<id>`.
A full URL, `//host` or a path with a scheme fails the step. Empty links to
the page of the run's asset (`/assets/<id>`), or to nothing when the run has no asset.

## Retries

The message carries an `idempotencyKey` built from the execution and the step. A retried or
redriven step gives each person the one message they already have. A new run sends again.
