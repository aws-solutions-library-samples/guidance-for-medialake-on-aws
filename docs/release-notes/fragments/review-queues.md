- **reviews:** Finish or cancel open reviews before upgrading. Reviews created before this
  release have no queue and cannot be read afterwards.
- **reviews:** After upgrading, add members to the **General** and **Identity** queues under
  Settings → Review Queues. Until a queue has members only administrators see its reviews.
- **reviews:** Requests that send `assignmentType` or `teamId` to `POST /reviews` or
  `POST /reviews/{id}/reassign` are refused. Send `queueId` and an optional `assignees` list;
  to give a team review work, make the team a member of the queue. `GET /reviews/queue` and
  `GET /reviews/queue/next` are gone: use `GET /reviews/queues/{id}/reviews`,
  `GET /reviews/filters/my-reviews/reviews` and `POST /reviews/queues/{id}/next`.
- **templates:** Reinstall News Persona Package and Person Identity Suite. Their pipelines
  drop `person_merge_review_type`, `person_merge_review_team_id` and `review_team_id`; set
  `person_merge_review_queue_id` or `review_queue_id` only to use a queue other than Identity.
  In pipelines built by hand, Human Review and Identity Review take a queue instead of a team.
