# Releases

This folder holds the release notes for Media Lake 2.

## Versions and tags

Versions follow `MAJOR.MINOR.PATCH`, with a suffix while a release is still being tested:

| Stage | Tag | Meaning |
|---|---|---|
| Beta | `v2.0.0-beta.N` | Early builds. Things can still change. |
| Release candidate | `v2.0.0-rc.N` | Feature-complete. Only fixes follow. |
| General availability | `v2.0.0` | The stable release. |

Each release has a tag with that name in the repository.

## Where to find release notes

- [Release index](index.md): every release, newest first, with its date and a short summary.
- `docs/releases/<tag>.md`: the full note for one release. It opens with the highlights, then
  lists any action you must take before upgrading, known issues, and what changed.
- [`CHANGELOG.md`](../../CHANGELOG.md): one section per release, listing every change.
- The repository's GitHub Releases page: the same note for each tag. Beta and release
  candidate builds are marked as pre-releases.

## Before you upgrade

Read the "required actions" in the note for every release between yours and the one you want.
A release that breaks compatibility says so there, with upgrade and rollback steps.
Media Lake 2 is a new deployment, not an upgrade of 1.x.

## How release notes are written

Every line in a release note and in `CHANGELOG.md` comes from the title of one merge request, so
the title is the release note. A reader who has never seen our branches or planning documents must
understand it from the line alone.

- Say what changed for a user or operator, in plain words: "Return images and audio from semantic
  search", not "T3.6 search fix" or "Bring in the Box connector package".
- No ticket or finding labels (`T1.1`, `D2`, `F-61`), no phase, story or epic numbers, no branch
  names, no names of internal tools.
- A breaking change names the old and the new thing (`PIPELINE_DATA_BUCKET` is now
  `RUNTIME_DATA_BUCKET`) and says what to do.

The generator leaves out what a reader cannot use: merge requests into integration branches,
branch syncs ("Bring origin/main into ..."), test-only and style-only changes, and any title that
is not a Conventional Commit. If a change is missing from a note, fix its merge request title, not
the generated file.
