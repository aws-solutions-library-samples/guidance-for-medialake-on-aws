# Media Lake: Google Cloud Storage connector, customer side

This Terraform folder sets up your Google Cloud project so Media Lake can read one bucket and
receive its change notices. It holds no secret and creates no key. Media Lake's AWS role signs
in to Google through workload identity federation.

Terraform `>= 1.5.7` (Infrastructure Manager's free version), provider `hashicorp/google ~> 6.0`.

## What it makes

`{s}` is the connector's 8-character short id, from the one input `medialake_setup`.

| Resource | Name | What it is for |
|---|---|---|
| APIs (`google_project_service`) | iam, iamcredentials, sts, pubsub, storage, cloudresourcemanager | Turns on what the rest needs. Left on when you delete the deployment. |
| Workload identity pool | `medialake-{s}` | The place that trusts Media Lake's AWS account. |
| Pool provider (AWS) | `medialake-aws` | Accepts only the one AWS account AND the one role named in `medialake_setup`. |
| Bucket IAM member | `roles/storage.objectViewer` on your bucket | Lets that role list and read the bucket. Nothing else. |
| Pub/Sub topic | `medialake-{s}` | Receives the bucket's notices. |
| Topic IAM member | `roles/pubsub.publisher` | Lets your project's Cloud Storage service agent publish to this topic. |
| Bucket notification | on your bucket | Sends object finalize, delete and archive notices (attributes only, no object data) to the topic. |
| Service account | `medialake-push-{s}` | The identity Pub/Sub signs each push with. It has no rights on anything. |
| Service account IAM member | `roles/iam.serviceAccountTokenCreator` | Lets your project's Pub/Sub service agent create tokens for that service account only. |
| Push subscription | `medialake-{s}` | Sends each notice to Media Lake's address with a signed token. No expiry, 7 days retention, retry from 10 s to 600 s. |

The bucket is only read by Terraform. The template never creates, changes or deletes it.
Everything is made in the project named in `medialake_setup` (the project ID you gave Media
Lake), which must be the bucket's own project. The Cloud Resource Manager API must already be
on in that project, because Terraform reads the project's number through it.

## Roles the deploying service account needs

Give the service account you pick for the deployment these roles (the Infrastructure Manager
wizard also asks for `roles/config.agent` for the service account, which lets it run
deployments):

| Role | Where | Why |
|---|---|---|
| `roles/config.agent` | project | Runs the deployment. |
| `roles/browser` | project | Reads the project (`resourcemanager.projects.get`) and the Cloud Storage service agent's address. |
| `roles/serviceusage.serviceUsageAdmin` | project | Turns on the six APIs. |
| `roles/iam.workloadIdentityPoolAdmin` | project | Makes the pool and provider. |
| `roles/pubsub.admin` | project | Makes the topic and subscription and sets the topic's IAM. |
| `roles/iam.serviceAccountAdmin` | project | Makes the push service account and sets its IAM. |
| `roles/iam.serviceAccountUser` | project | Pub/Sub requires the creator of a push subscription to act as its service account. The service account does not exist yet, so the role is granted on the project. |
| `roles/storage.admin` | the one bucket only | Reads the bucket, sets its IAM policy and adds the notification. Grant it on the bucket, not the project. |

You can remove these roles once the deployment has been created. Keep them if you want to
update or delete the deployment later.

## Console steps

1. Turn on the Cloud Resource Manager API in the bucket's project, before anything else. In the
   console: **APIs & Services**, **Enable APIs and services**, search for "Cloud Resource Manager
   API", **Enable**. Or run `gcloud services enable cloudresourcemanager.googleapis.com`.
   Without it the deployment stops with `SERVICE_DISABLED`.
2. In Google Cloud console, open **Infrastructure Manager** and choose **Create deployment**.
3. Pick the project of the bucket, a region and a name.
4. Source: **Git**. Repository: `https://github.com/aws-solutions-library-samples/guidance-for-medialake-on-aws`.
   Directory: `extensions/connectors/gcs/1.0.0/customer`. Ref: the release tag Media Lake shows.
5. Input: add one value, `medialake_setup`, and paste the value from the Media Lake setup screen.
6. Service account: pick or make the one with the roles above.
7. Choose **Create**. Wait until the deployment state is **Active**.
8. Back in Media Lake, choose **Check connection**.

## Cloud Shell steps (instead of Infrastructure Manager)

Cloud Shell does not come with Terraform. Its `terraform` name is a stand-in that only prints
install advice, so install Terraform first and call it by its full path.

1. Turn on the Cloud Resource Manager API: `gcloud services enable cloudresourcemanager.googleapis.com`.
2. Install Terraform `>= 1.5.7` from HashiCorp's apt repository. The install lasts one Cloud
   Shell session.
3. Copy this folder's `.tf` files into an empty folder and change to it.
4. Run `/usr/bin/terraform init`.
5. Run `/usr/bin/terraform apply -var 'medialake_setup=<the value from Media Lake>'` and answer `yes`.
6. Back in Media Lake, choose **Check connection**.

Keep the folder's `terraform.tfstate` file. `/usr/bin/terraform destroy` needs it to remove the
resources later.

## How to check it worked

- The deployment in Infrastructure Manager shows **Active** and lists the resources above.
- In Media Lake, **Check connection** passes.
- Upload a test object to the bucket. The subscription `medialake-{s}` (Pub/Sub, Subscriptions)
  shows no growing backlog, and the object appears in Media Lake after the next notice.

If the deployment fails at the first step, the message names the value in `medialake_setup`
that is wrong. Copy the whole value again from Media Lake.

## How to remove it

Delete the deployment in Infrastructure Manager (choose **Delete** and keep the default of
deleting the resources). This removes every resource in the table except the APIs, which stay on.
Your bucket and its objects are not touched. Then delete the connector in Media Lake.

## What Media Lake can and cannot do with it

Can:
- List and read the objects of that one bucket (`roles/storage.objectViewer`), and only from
  the one AWS role named in the setup value.
- Receive a notice (object name, bucket and event type) when an object is created, replaced,
  deleted or archived.

Cannot:
- Write, delete or change any object or any setting of the bucket.
- Read any other bucket or any other resource in your project.
- Be reached by any other AWS role or account: the provider refuses them.
