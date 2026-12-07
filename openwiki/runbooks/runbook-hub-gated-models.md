---
type: Runbook
title: Granting access to a gated Hugging Face model
description: What to do when a Hub import is refused with GATED_NO_TOKEN or GATED_ACCESS_DENIED, including
  the first install of a gated model such as FLUX.1-schnell.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-11T23:10:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-11T23:10:00+00:00'
sources:
- id: hub-vetting
  title: hub_vetting.py
  resource: ../../scripts/model_runtime/hub_vetting.py
- id: stage-bundle
  title: stage_bundle.py
  resource: ../../scripts/model_runtime/stage_bundle.py
- id: hf-catalog
  title: huggingface-catalog.yaml
  resource: ../../extensions/models/huggingface-catalog.yaml
---

# Granting access to a gated Hugging Face model

Some Hub repositories are gated: their files can be read only by an account that accepted
the author's terms. FLUX.1-schnell is one. Media Lake reads them with the deployment's **Hub
import token**, and only the staging build ever sees that token (R9.5). Both refusals below
carry the same links and steps in their `help` field, so the install confirmation shows them.

| Refusal | Meaning |
|---|---|
| `GATED_NO_TOKEN` (preflight) | The repository is gated and the deployment has no Hub import token. |
| `GATED_ACCESS_DENIED` (preflight or staging) | A token was sent and the Hub answered 401 or 403. Either the account has not been granted access, or the token cannot read gated repositories. |

## Steps

The example uses FLUX.1-schnell. For another model, replace the model URL with
`https://huggingface.co/<owner>/<name>`.

1. **Have a token.** Create a fine-grained token at
   [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens) under the account
   that will own the access. Under **Repositories**, tick **Read access to contents of all public
   gated repos you can access**. Give it no write, admin or inference permission: the token
   check refuses a token that has them. Set it as the deployment's Hub import token.
2. **Accept the terms.** Signed in as that same account, open the model page, for example
   [huggingface.co/black-forest-labs/FLUX.1-schnell](https://huggingface.co/black-forest-labs/FLUX.1-schnell).
   Fill in the access form if one is shown and click **Agree and access repository**. You are
   accepting the license on that account's behalf, so the person doing it must be allowed to.
3. **Wait for approval if the model needs it.** Some authors grant access at once (FLUX.1-schnell
   does); others review each request. Check the state at
   [huggingface.co/settings/gated-repos](https://huggingface.co/settings/gated-repos). It must
   say accepted.
4. **Retry.** Run the preflight again. A staging build that already failed with
   `GATED_ACCESS_DENIED` is re-queued by retrying the install.

## If it still fails

- The token belongs to another account than the one that accepted the terms. Acceptance is per
  account, not per token.
- The token is fine-grained and the gated-repos permission was not saved. Edit it again and
  confirm the box is ticked.
- The author has not approved the request yet, or rejected it. The gated-repos page shows which.
