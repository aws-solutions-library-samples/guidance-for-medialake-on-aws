### Connector sync for very large buckets

S3 Batch now lists the bucket itself and hands each object to a short-lived intake
function, and a shared consumer works through the backlog at a pace you set, so a
sync of tens of millions of objects no longer depends on the engine listing the
bucket. Each sync's **Details** shows a live view of every stage with the backlog,
the rate and recent logs, and lets you speed the consumer up or slow it down while
it runs. Failed objects are counted by reason and by prefix and can be retried all
at once or one group at a time.
