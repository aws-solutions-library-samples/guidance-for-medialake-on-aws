# Console

Today's application as a Space, for administrators, Editors and the Platform operator set. It
cannot be disabled. Opening it needs the entry permission `spaces.console:open`.

## When to use

It is the home of the root routes (`/`, `/assets`, `/settings`, ...). The shell attaches
Console's sidebar by path and puts Console's search and its upload, assistant and Bin buttons
in the top bar's centre slot. No route file moves.

## Gotchas

- The launcher's Console tile opens `/`. The address `/s/console/` redirects to `/`.
- These root pages are not Console's and stay open to every signed-in user, under the top bar
  alone: `/me`, `/me/agents`, `/oauth/callback`, `/integrations/oauth/callback`,
  `/interrupts/<id>`, `/chat/<id>` and `/help`.
- Console holds the Space id `console`, so its API requests carry `X-Space-Id: console`.
- It shows no text of its own, so the folder has no `locales/`.
