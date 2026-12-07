# Issue tracker: GitHub

Issues and pull requests for this project live on the public GitHub repository
`aws-solutions-library-samples/guidance-for-medialake-on-aws`. Use the [`gh`](https://cli.github.com/)
CLI; inside a clone of that repository it infers the repository from `git remote -v`, otherwise pass
`-R aws-solutions-library-samples/guidance-for-medialake-on-aws`.

Media Lake v2 is published on the `v2-beta` branch. `main` and `latest-release` hold v1: an issue
or pull request about v1 is answered there, not here.

A pull request is never merged on GitHub: each release replaces the `v2-beta` tree with a
snapshot. A maintainer applies an accepted pull request upstream, and it ships, with credit, in the
next beta (see `CONTRIBUTING.md`).

## Conventions

- **Create an issue**: `gh issue create --title "..." --body "..."`. Use `--body-file -` with a heredoc for multi-line bodies.
- **Read an issue**: `gh issue view <number> --comments`. Use `--json title,body,labels,comments` for machine-readable output.
- **List issues**: `gh issue list --label "..." --json number,title,labels`.
- **Comment on an issue**: `gh issue comment <number> --body "..."`.
- **Apply / remove labels**: `gh issue edit <number> --add-label "..."` / `--remove-label "..."`.
- **Close**: `gh issue close <number> --comment "..."`.
- **Pull requests**: `gh pr view <number> --comments`, `gh pr diff <number>`, `gh pr comment`.
  Writing to GitHub (comments, labels, closing) is public and permanent: draft the text for the
  user and post it only after they approve it.

## Pull requests as a triage surface

**PRs as a request surface: yes.** A contributor's pull request is triaged with the same labels
and states as an issue:

- **List outside PRs for triage**: `gh pr list --json number,title,author,authorAssociation`, keeping
  PRs whose `authorAssociation` is not `OWNER`, `MEMBER` or `COLLABORATOR`.
- **Comment / label / close**: `gh pr comment`, `gh pr edit --add-label`/`--remove-label`, `gh pr close`.

GitHub numbers issues and pull requests in one sequence, so `#42` names exactly one of them.

## When a skill says "publish to the issue tracker"

Create a GitHub issue.

## When a skill says "fetch the relevant ticket"

Run `gh issue view <number> --comments`.

## Wayfinding operations

Used by `/wayfinder`. The **map** is a single issue with **child** issues as tickets.

- **Map**: an issue labelled `wayfinder:map`, holding the Notes / Decisions-so-far / Fog body (`gh issue create --label wayfinder:map`).
- **Child ticket**: an issue with `Part of #<map>` at the top of its body and the label `wayfinder:<type>` (`research`/`prototype`/`grilling`/`task`). Once claimed, it is assigned to the driving dev.
- **Blocking**: a `Blocked by: #<n>, #<n>` line at the top of the body. A ticket is unblocked when every blocker is closed.
- **Frontier query**: `gh issue list --search "\"Part of #<map>\" in:body" --state open --json number,title,labels,assignees,body`, keeping issues with a `wayfinder:<type>` label, no open blocker and no assignee; first in map order wins.
- **Claim**: `gh issue edit <n> --add-assignee @me`, the session's first write.
- **Resolve**: `gh issue comment <n> --body "<answer>"`, then `gh issue close <n>`, then append a context pointer (gist + link) to the map's Decisions-so-far.
