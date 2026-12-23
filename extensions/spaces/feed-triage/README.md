# Feed triage

An example Space: a social feed to sort with yes-or-no decisions. It opens at
`/s/feed-triage/`. The posts are fixture data inside the Space, and the decisions live in the
page only, so a reload starts again. It is the second example, built from the starter
(`extensions/spaces/starter`), and it uses only the `ui` and `shell` entry points.

## When to use

As a model for a Space with its own data and its own small screens, and to see how a Space
shows a feature that is not connected yet.

## Gotchas

- The import button is a stub. It says it is not connected and makes no network call. The real
  data source is parked until after the first release of Spaces.
- It is marked `example: true`, so a build with `deployment.spaces_exclude_examples` on leaves
  it out (the default; the dev environment turns it off).
- Opening it needs the entry permission `spaces.feed-triage:open`. It asks for no other scope.
