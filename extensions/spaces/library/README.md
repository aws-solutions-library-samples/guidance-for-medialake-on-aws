# Library

The Space for people who find and watch, not administer: search, assets, asset detail,
collections and entities, with the Bin and the assistant panel. It opens at `/s/library/`
(`search`, `assets`, `assets/<id>`, `collections`, `collections/<id>`, `entities`,
`entities/<id>`). Opening it needs the entry permission `spaces.library:open`, which Viewers
and Editors hold.

## When to use

For a Viewer, Library is the whole application. For others it is the lighter way in. A root
link to an asset, a collection or an entity (`/assets/<id>`) opens here when the resolver
picks it: the last-used Space that handles the kind, else Library, else Console.

## Gotchas

- The pages are Console's own page components, not copies. Their links name Console's
  addresses and Library moves them under `/s/library/` through one path map
  (`src/paths.ts`, applied by `PathMapProvider`). A page Library does not have (the asset
  editor, workflows, settings, review) keeps Console's address, which a Viewer cannot open.
- Each page shows the missing-scope notice only when it needs a scope the user lacks
  (`search:read`, `assets:read`, `collections:read`, `entities:read`).
- Copying a link from Library copies the Library address; a recipient who cannot open Library
  is sent by the resolver to where they can open that resource.
