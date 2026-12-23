# Live check: Google Cloud Storage connector 1.0.0

Everything in the worker's tests runs against an in-memory Google. Nobody has yet shown that
the real Google accepts what the worker sends or sends what the worker expects. This is the
short script a person runs once, on a dev deployment of Media Lake and one test Google project,
before the connector is offered to anyone. Nothing here writes to Google except the test
uploads you make yourself.

## What the tests cannot prove

| Design item | Claim | Which step proves it |
|---|---|---|
| V1 | Google accepts the signed AWS `GetCallerIdentity` request in the exact shape `gcs_auth.aws_subject_token` builds (field names, header spelling, the regional STS URL), and the token it returns reads the bucket | 3 and 4 |
| V6 | Many notices for one bucket are handled quickly enough with the 64 ordering groups of the `gcs_pubsub` profile | 9 (optional) |
| V12 | A Cloud Storage notice has the attributes the hint parser reads (`eventType`, `bucketId`, `objectId`, `objectGeneration`, `overwrittenByGeneration` on the delete that an overwrite causes), and the signed push token carries the `email` and `email_verified` claims the endpoint checks | 5 to 7, and keep each notice as a test fixture |
| V7 | Infrastructure Manager takes the one long `medialake_setup` value (six keys) | 1 |
| V14 | `awscrt` is in the Lambda runtime, so CRC32C runs fast (the pure-Python fallback is about 0.8 s per 5 MiB) | 8 |
| A.8 | The Terraform's pool, provider condition and grants match the names the worker signs in with | 3 |

## Before you start

- A dev deployment of Media Lake with this connector type published, and an admin session.
- A test Google project (note its **id** and **number**) and one empty test bucket in it. You
  need rights to deploy Infrastructure Manager deployments there.
- `gcloud` signed in to that project, to read logs and to upload test objects.

## Steps

1. **Create the connector.** In Media Lake, create a Google Cloud Storage connector with the
   project id, project number and bucket name. It ends in "Waiting for setup". The setup panel
   shows the repo, the folder `extensions/connectors/gcs/1.0.0/customer`, the release tag and
   one value, `medialake_setup`. Copy the value. *Expect:* the decoded JSON has six keys
   (`aws_account_id`, `aws_role_name`, `endpoint_url`, `bucket_name`, `connector_short_id`,
   `project_id`) and no secret. *If Infrastructure Manager refuses the long value (V7):* write
   down the error, and ask for the five-plain-values fallback.
2. **Deploy the template.** Google Cloud console, Infrastructure Manager, Create deployment,
   source Git, paste the repo, folder and tag, paste `medialake_setup`, choose a service
   account with the roles the panel lists, create. *Expect:* the deployment reaches Active. The
   topic, subscription, pool and push service account exist, named `medialake-{shortId}`.
3. **Sign-in (V1).** In Media Lake press Check connection. *Expect:* the row `sign_in` is
   `pass`. If it fails, the row says `SIGN_IN_REFUSED`: in Google, open Logs Explorer and look
   at the Security Token Service entries for the project, which name the reason (wrong
   audience, a provider condition that does not match the role, a malformed subject token).
   Write the reason down: it decides whether the subject-token shape needs a change.
4. **Read.** *Expect:* the row `read` is `pass` (one page of the bucket listed). `READ_DENIED`
   means the bucket grant to the pool's role is missing or names another role.
5. **An event (V12).** Check connection again. *Expect:* `events` is `warn` (`NO_EVENT_YET`)
   and the connector activates (warn does not block). Now upload one object:
   `gcloud storage cp ./clip.mp4 gs://BUCKET/live-check/clip.mp4`. Within a minute the
   connector's page shows a last event time, and the object is copied (step 7). If nothing
   arrives, read the push subscription's delivery errors in Pub/Sub: a 401 from the endpoint
   means the token's audience or sender did not match; a 4xx other than 401 names the hint
   field the endpoint refused. Keep the push body of one real notice (the attributes only) as
   a fixture under `backend/tests/webhooks`.
6. **A count.** Activation starts a count by itself. *Expect:* the sync history shows a `count`
   entry with the bucket's object and byte totals, and nothing was copied by the count.
7. **A copy.** Press Start copy. *Expect:* every object in the bucket becomes an asset of the
   Google connector in the Media Lake web app, the asset's locations show the Original
   `live-check/clip.mp4`, and the sync ends `completed`. In the connector's logs there is no
   `checksum_mismatch`. Then overwrite the object (`gcloud storage cp` again with other
   bytes): *expect* a second version of the same asset within a minute. Delete it: *expect*
   the asset kept and marked removed (or in the trash, if the connector is set to move it).
8. **CRC32C speed (V14).** Upload one file of about 1 GiB and copy it. In the copy function's
   log, compare the run time with 0.8 s per 5 MiB (about 160 s of hashing). A run far faster
   means `awscrt` is present. If it is slow, tell the build owner: the fix is to bundle
   `awscrt` in the shared layer.
9. **Optional, V6.** Upload 5,000 small objects with `gcloud storage cp -r` and note how long
   the connector takes to queue them all from the first to the last event. Record the rate.
10. **Delete.** Delete the connector. *Expect:* open uploads aborted, the landing bucket kept,
    and nothing changed in Google. Delete the Infrastructure Manager deployment yourself.

## What to write down

For each step: the time (from `date -u`), pass or fail, and for a failure the Google error code
and the log entry. Do not paste tokens, signed requests or object contents anywhere.
