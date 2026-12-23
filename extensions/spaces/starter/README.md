# Starter

An example Space that tours the Spaces SDK. It opens at `/s/starter/` and uses at least one
item from each of the five entry points: a themed page and a toggle (`ui`), a grid of the
newest files with the video player (`media`), the browse hook and a permission gate (`data`),
the top-bar slot and a stored setting (`shell`), and the chat panel (`agents`). Copy the
folder to begin a Space of your own, and read `extensions/spaces/AUTHORING.md`.

## When to use

As a model while writing a Space, and as a check that the SDK works end to end. It is marked
`example: true`, so a production build can leave it out.

## Gotchas

- It imports only the five SDK entry points, `react` and its own folder. A test lints its
  source with the customer rule, so a stray application import fails.
- The chat panel opens from the shell's assistant button; the SDK has no call to open it.
- Opening it needs the entry permission `spaces.starter:open`. The scopes in its manifest
  decide what the user sees once inside; a missing one shows a notice.
