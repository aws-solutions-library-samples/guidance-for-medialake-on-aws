# Send Email

`send-email` · latest **1.0.0** · runs as `lambda`

> Sends structured transactional email. Replaces free-text recipient lists with a structured array, adds HTML/plain-text switching, and supports attachments.

Sends structured transactional email. Replaces free-text recipient lists with a structured array, adds HTML/plain-text switching, and supports attachments.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Incoming trigger to send the email |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `success` |  | Emitted when the email is sent successfully |
| `failure` |  | Emitted when the email fails to send |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `to_recipients` | To | `textarea` | config | `` |  | One email address per line |
| `cc` | CC | `text` | config | `` |  | Optional comma-separated CC recipients |
| `bcc` | BCC | `text` | config | `` |  | Optional comma-separated BCC recipients |
| `reply_to` | Reply-To | `text` | config | `` |  | Optional reply-to address |
| `subject` | Subject | `text` | config | `` |  | Email subject line |
| `content_type` | Content Type | `select` | config | `html` |  | Whether the body is HTML or plain text |
| `body` | Body | `textarea` | config | `` |  | Email body. Supports template variables. |
| `attachments` | Attachments | `keyvalue` | config | `{}` |  | Map of filename to S3 URI for attachments |
| `priority` | Priority | `select` | config | `normal` |  | Delivery priority header |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Sends structured transactional email. Replaces free-text recipient lists with |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
