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
