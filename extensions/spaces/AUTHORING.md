# Authoring a Space

Read [`extensions/README.md`](../README.md) first. This page is what is specific to Spaces.
Start from the example in [`extensions/spaces/starter`](starter/README.md): copy its folder,
change the id, and keep what you use.

A Space is a screen area the user opens from the launcher, at `/s/<id>/`. It has its own
layout, routes, strings and top-bar controls. It is built from the **Spaces SDK**, not from
the application's own code.

## Files

```
extensions/spaces/<id>/              # e.g. starter. Lower-case letters, digits and single dashes
  README.md                          # what it is, when to use it, gotchas
  <version>/                         # bare semver, 1.0.0 (G5)
    space-manifest.json              # SpaceManifest: what it is, machine-readable, strict
    release.yaml                     # when and why, immutable
    src/index.tsx                    # the root component, default export
    src/...                          # your own files
    locales/en.json, fr.json         # your own strings
```

`extensions/spaces/first-party.yaml` lists the ids that belong to the product. A customer
Space with one of those ids is dropped by the sync step, with a warning. Do not edit it for a
customer Space. A customer Space is any Space whose id is not on that list, whether its folder is under
`extensions/spaces/` or in a customer root (`--customer-root <dir>` or
`MEDIALAKE_CUSTOMER_SPACES_DIRS`). Lint applies the import rule below to it. The starter's id is
on the list, so for a trial copy give yours an id that is not.

## The manifest

`space-manifest.json` is strict: an unknown key is an error. The model is `SpaceManifest` in
`shared_utilities/space_manifest.py`; the generated `space-manifest.schema.json` is what the
sync step checks against.

| Field | What to put |
|---|---|
| `id` | The folder name. Not `shell`. |
| `name`, `description` | The launcher tile's name, and a label of at most 200 characters. |
| `icon` | The name of a `lucide-react` icon on the launcher's list (`frontend/src/features/spaces/components/SpaceIcon.tsx`). Any other name draws a generic grid icon, and the sync step does not check it, so look at the tile in the launcher. |
| `accent` | The tile colour: teal, amber, violet, rose, coral, blue, green or slate. |
| `tagline` | The short line under the tile's name, at most 40 characters. |
| `version` | Equal to the version folder. |
| `entry` | Always `src/index.tsx`. |
| `scopes` | The permissions the Space needs, such as `assets:read`. Each must parse (G29). |
| `handles` | Resource kinds the Space can open (`asset`, `collection`, `entity`) and the route for each. |
| `example` | `true` for an example. A build leaves examples out when the deployment setting `deployment.spaces_exclude_examples` is true (the default; the dev environment turns it off). |

## Scopes and who may open the Space

Two different things:

- **Entry permission.** `spaces.<id>:open` lets a user open the Space at all. Without it the
  route shows a "no access" screen. It is granted through permission sets, not by the manifest:
  an administrator adds the string `spaces.<id>:open` to a permission set (Settings, Permissions),
  or the set holds the tenant wildcard `*:*`, which grants every Space. A set that names a Space
  absent from the build grants nothing.
- **Scopes.** The permissions the Space's screens rely on. A user who opens the Space and lacks
  one sees a notice, and `useSpace().missingScopes` names it. The server still decides every
  request: a scope in a manifest grants nothing.

## The SDK

A Space imports from five entry points, `react`, and its own folder. Nothing else.

| Entry point | What is in it |
|---|---|
| `@medialake/spaces-sdk/ui` | `Button`, `ButtonGroup`, `ToggleButton`, `Toolbar`, `Tooltip`, `Menu`, `MenuItem`, `MenuSeparator`, `Dialog`, `Tabs`, `TabList`, `Tab`, `TabPanel`, `TabStrip`, `Select`, `SelectItem`, `Input`, `TextField`, `TextArea`, `Checkbox`, `Switch`, `Surface`, `Separator`, `Label`, `Badge`, `Chip`, `Avatar`, `Spinner`, `Skeleton`, `ProgressBar`, `toast` |
| `@medialake/spaces-sdk/media` | `AssetCard`, `CompactAssetCard`, `CollectionCard`, `EntityCard`, `VirtualCardGrid`, `CardGridSkeleton`, `CardConfigProvider`, `useOmakasePlayer`, `OmakaseVideoPlayer`, `OmakaseAudioPlayer`, `CommentsPanel` |
| `@medialake/spaces-sdk/data` | `api`, `ApiError`, `createResourceHooks`, `useAsset`, `useAssetBrowse`, `useContentSearch`, `useCollections`, `useCollection`, `useCollectionItems`, `useEntities`, `useEntity`, `usePermission`, `Can`, `PermissionGate`, `useRealtimeChannel` |
| `@medialake/spaces-sdk/shell` | `useSpace()`, `useSpaceT()`, `TopBarSlot`, `useSpacePreference(key)`, `useSpacePreferences(prefix)`, `useSpaceTitle(title)`, `openIn(spaceId, resource)` |
| `@medialake/spaces-sdk/agents` | `ChatPanel`, `AssetBinPanel`, `BinToggleButton`, `AssetBinAgentTools` |

Every export has a story in the "Spaces SDK" section of Storybook (`pnpm storybook` in
`frontend/`), with its props and a working example. Look there first.

The SDK is version 0.x. It has no stability promise until a Space written outside the team
ships: an export can change or go. In this phase the entry points are path aliases over code
that stays where it is; they will become real packages later without a change to any import.

Left out on purpose: create, delete, bulk and share hooks (a Space reads), the timeline, and
the session list and results tabs of Agents.

`openIn(spaceId, resource)` hands an asset, a collection or an entity to another Space
("Open in Library"). `resource` is `{ kind: 'asset' | 'collection' | 'entity', id }`. The shell's
resolver decides where it opens: the named Space when the user can open it and its manifest
`handles` that kind, otherwise where a root link to that resource would open (the last-used
Space that handles it, then Library, then Console). It resolves `true` when it navigated and
`false` when the user can open no Space that handles the kind. To be the target of `openIn`
and of root links, list the kinds you serve in `handles` with the route of each, for example
`{ "kind": "asset", "route": "/s/<id>/assets/$assetId" }`.

### Rules the build holds you to

- **Imports.** A customer Space may import only the five entry points, `react` and files inside
  its own folder. The lint rule `spaces/sdk-only` fails on anything else: `@/...`, another
  package, a path that leaves the folder, a computed `import()`, `require`, `import.meta.glob`
  and any other use of `import.meta` than `import.meta.<name>`. First-party Spaces may also
  import application modules.
- **Files.** The sync step accepts only the file kinds listed under "What the build refuses".
- **Network.** Reach the API through `api` or a data hook. `fetch`, `XMLHttpRequest`,
  `WebSocket`, `EventSource` and `navigator.sendBeacon` fail the lint rule.
- **Error boundary.** The shell wraps every Space in one. You need not add it.
- **Strings.** Put text in `locales/en.json` and read it with `useSpaceT()`. First-party Spaces
  ship `en.json` and `fr.json` with the same keys; the sync step checks it. A Space with no
  `locales` folder passes silently, so add the folder if the Space shows any text.
- **Look.** Use the `ui` components and theme tokens (`var(--color-text)`, `text-status-error-text`),
  never raw colours. Check the Space in light and dark, and with glass and solid surfaces
  (the Storybook toolbar sets both).

## Preferences

`useSpacePreference(key)` stores one JSON value per user, Space and key (16 KB per item, 200
items per user and Space). The hook binds the Space's own id, so a call through it never names
another Space. The server scopes items to the tenant and the user, not to the Space, and it
does not stop a Space from calling `api` for another Space's items of the same user. The
binding keeps honest code honest; it is not a boundary. A failed read is an error, never an
empty value; an absent key reads as `exists: false`. `set` and `remove` reject when the server
refuses, so the caller decides what to show.

## Sessions

The shell saves where the user left each Space and lists it in "Recent sessions" on the
launcher. A Space does nothing for this. `useSpaceTitle(title)` is the one hook it may call: while
the component is mounted, `title` names the Space's row instead of the title the shell builds
(Space name, page label, search words). The title stays in memory; the shell writes the saved
place itself. A Space gets only the path of its address, not the query, so a customer Space
reopens at its path.

## What `api` can reach

`api` is on the approved export list, and it is the full client. `api` can call any route the
signed-in user may call, with the user's token, writes included. That covers other Spaces'
stored items of the same user, and a path with `..` can leave the `/v1` prefix on the same
host. It cannot reach another user or another tenant: the server decides by token. In phase 1
a Space is trusted to use `api` for its own data; a per-Space rule on the server is a phase 2
item. The same holds for `useRealtimeChannel`: it can subscribe to any channel the user may.

## What the build refuses, and what it does not

A customer Space is any Space whose id is not on `first-party.yaml`. Two controls hold it to
the SDK. First-party Spaces are reviewed code and are not held to either.

**The limit.** These checks guard against mistakes, not against a hostile author. A Space runs
in the page with the signed-in user's session, so whoever can write customer Spaces ships code
to every user of the deployment. Treat who may add a customer Space as a trust decision; the
checks below catch the slips an honest author makes, and they are tested against the ways such
slips look, not against every way a determined author could spell a bypass.

**The sync step refuses files.** It runs before every build and inside the deploy's synth, so
it holds at deploy. It stops with the file named; it does not skip. It accepts these kinds:

- script: `.ts`, `.tsx`, `.mts`, `.cts`, `.js`, `.jsx`, `.mjs`, `.cjs` (any letter case);
- data and assets, in lower case only: `.json`, `.css`, `.png`, `.jpg`, `.jpeg`, `.gif`,
  `.webp`, `.avif`, `.svg`, `.ico`.

Everything else fails the build: a file with no extension, `.md`, `.html`, `.vue`, `.yaml`,
`.wasm`, fonts (`.woff`, `.woff2`, `.ttf`, `.otf`), `.txt`, a double extension such as
`x.ts.bak`, a trailing dot, a dotfile such as `.npmrc`, and a capitalised data kind such as
`x.JSON`. The list is closed, so a kind that is not on it fails whether or not it would be
harmless. Some unknown kinds fail for a further reason: the bundler reads `.md`, a file with no
ending and a file with an unknown ending as script (and `x.JSON` or `x.CSS` as script too).
So do the files that build tools read as configuration, wherever they sit and in any case:
`package.json` (it can point an import out of the folder), `tsconfig*.json`, `jsconfig*.json`
and `postcss.config.*`.

A stylesheet that loads a script at build time fails too: `@plugin` or `@config`, also with a
comment inside the name or between the `@` and the name (`@plu/**/gin`, `@/**/config`), also
written with a CSS escape, in any letter case, in any stylesheet of the Space. Ordinary CSS is
accepted: comments, `url(logo@2x.png)`, `@media`, `@import "./b.css"` of a stylesheet of the
Space. A stylesheet that imports an application stylesheet is not refused.

**The lint rule refuses code.** It runs on every script file of a customer Space, tests and
`node_modules` folders included, and a comment cannot switch it off. It refuses an import of
anything but the five entry points, `react` and a path inside the Space's own folder; a
computed `import()`; `require`; `import.meta.glob`; any use of `import.meta` other than a
direct `import.meta.<name>` (no computed key, alias, destructuring or argument); a comment
that names a JSX source or factory (`@jsx`, `@jsxFrag`, `@jsxImportSource`, `@jsxRuntime`);
`fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource`, `navigator.sendBeacon`; and a worker.
An import that stays inside the folder is allowed, including a folder (`./dir`) and a path
without its extension: the bundler resolves them inside the folder (checked in
`customerBoundary.e2e.test.ts`). The rule finds a Space's folder from the project root plus
`src/spaces/<id>`, so a checkout that sits under a path holding `/src/spaces/` is held the same
way. The deploy build runs no lint, so on a customer Space the sync step holds the same two
rules at deploy: it scans every script file it copies, and refuses an import, `require(` or
`import()` of anything outside the allowed list, and the network calls named above, with the
file, the line and what to use instead. A comment or a quoted text that holds one of those words
is not refused. The scan is a guard against mistakes, not against a hostile author: it refuses
the plain spellings only. The build also type-checks the application and every Space (config
`frontend/tsconfig.build.json`, which leaves out test files: they are never bundled and may read
files outside `frontend/`), so a type error in a Space fails the deploy. A Space's own test files
are checked by `pnpm typecheck`, not by the deploy build. Check the import rule yourself with
`pnpm exec eslint src/spaces/<id>`.

**What neither refuses.** What the browser does at run time: a script, image, frame or
stylesheet loaded from another host, `window.open`, `eval`, or a call reached through an alias
such as `const w = window; w.fetch(...)`. Lint cannot stop those. A Content Security Policy on
the app is the control for them, and that is a deploy decision made after phase 1.

**What the scan does not cover, and what it refuses by mistake.** The scan reads tokens, not a
parse tree. It does not cover `import.meta.glob` or `new Worker(new URL(...))`: the lint rule
does, and the deploy runs no lint. A member, prop, parameter, method or class field that is only
named `fetch` is accepted; a call `fetch(...)` and `= fetch` are refused. Prose in JSX text that
holds `fetch(`, `from 'x'` or `import 'x'` is refused, so put such text in a string. An
apostrophe in JSX text hides the rest of its line from the scan. A bare `fetch` handed on as an
argument (`foo(a, fetch)`), `(fetch)(x)` and `fetch?.(x)` are not caught either, so do not rely on
the scan to find them. It also refuses two kinds of ordinary code by mistake when the line before
has no `;`: an interface member written as a method (`fetch(): void`) and a class method with a
return type (`fetch(): void {}`). End the line before with `;`.
A bare `fetch` after `return` (`return fetch;`) is refused, but the same name in parentheses (`return (fetch);`) is not caught.

## Walkthrough

1. Copy `extensions/spaces/starter` to `extensions/spaces/<id>`; rename the version folder if
   you need another version.
2. Edit `space-manifest.json`: id, name, icon, accent, tagline, scopes, `example`.
3. Edit `release.yaml` (same schema as the other families; `change_kind` per the version
   delta, G9; a first version takes `feature`) and `README.md`.
4. Write `src/index.tsx` and your own files; strings in `locales/`.
5. `cd frontend && pnpm dev` (the sync step copies the Space to `frontend/src/spaces/<id>/`,
   a generated, git-ignored folder: edit `extensions/`, never the copy).
6. Give a test user `spaces.<id>:open` (see "Scopes and who may open the Space"), then open
   `/s/<id>/`.
7. `make lint-extensions`, then `cd frontend && pnpm exec eslint src/spaces/<id> && pnpm typecheck`
   (plain `pnpm lint` also reports old findings in files that are not yours).

A Space's version record describes its own folder. A change to application code that a
first-party Space imports does not need a new Space version.
