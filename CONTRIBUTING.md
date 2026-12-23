# Contributing to Media Lake

Thank you for your interest in contributing. Bug reports, fixes, new pipeline nodes, documentation
and feedback are all welcome.

Media Lake v2 is published on the **`v2-beta`** branch. The `main` and `latest-release` branches
hold Media Lake v1; issues and pull requests about v1 belong there.

Read this document before you open an issue or a pull request. How the code is organised and the
rules every change follows are in [`AGENTS.md`](AGENTS.md); it is written for coding agents, and it
applies to people too. How the system works is in [`openwiki/`](openwiki/index.md).

## Reporting bugs and requesting features

Use GitHub Issues. Before you open one, check the existing open and recently closed issues. A
useful report includes:

- what you did, step by step, and what happened instead of what you expected;
- the Media Lake version (the `VERSION` file, or the release you deployed);
- the AWS Region and anything unusual about your deployment;
- relevant logs or error messages, with account ids, resource names and URLs removed.

## Reporting a security issue

If you discover a potential security issue in this project, notify AWS Security through the
[vulnerability reporting page](https://aws.amazon.com/security/vulnerability-reporting/). Please
do **not** open a public GitHub issue.

## Setting up

Prerequisites: Node.js 24 (`.nvmrc`), Python 3.13, [`uv`](https://docs.astral.sh/uv/), `pnpm`,
the AWS CLI and the AWS CDK CLI.

```bash
./scripts/setup-local.sh     # check prerequisites and install dependencies
make test-setup              # build the test environments
make install-hooks           # optional: pre-commit hooks (formatting, lint, secret scan)
```

Deploying to your own account is described in [`README.md`](README.md).

## Making a change

1. Fork the repository and branch from `v2-beta`.
2. Keep the change focused on one thing. Large or cross-cutting changes (an API, event or schema
   contract, authorization, tenant isolation, a data migration) need agreement first: open an
   issue describing the problem and the design you propose before writing the code.
3. Follow the rules in `AGENTS.md`. The ones reviews catch most often:
   - all user-facing strings go through i18n, in English and French;
   - no `console.log` or `print()`; use the project's loggers;
   - validate input with Pydantic at every API boundary;
   - an extension change (a node, template, model or image under `extensions/`) is a **new
     version directory** with its own `release.yaml`, never an edit to a released version.
4. Test at the right scope (see "Test scoping" in `AGENTS.md`):

   ```bash
   make test-scope              # the suites your change touches
   make test-scope LINT=1       # plus lint on the changed files
   make lint-extensions         # when you changed anything under extensions/
   tools/knowledge/knowledge.sh check   # when you changed behaviour the knowledge base describes
   ```

5. Update the knowledge base (`openwiki/`) and the user guide (`frontend/user-guide/`) when your
   change alters behaviour they describe.

## Commit messages and pull request titles

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>)!: <Summary in the imperative, capitalised, no trailing period>

Why the change is needed, what was wrong, how it was verified. Wrap at 72.

BREAKING CHANGE: <what breaks> — <what to do instead>      (one line; only when breaking)
```

- Types: `feat`, `fix`, `perf`, `refactor`, `docs`, `test`, `style`, `ci`, `build`, `chore`,
  `revert`.
- Scope: the domain or package the change is about (`entities`, `search`, `pipelines`,
  `canvas`, `infra`, a node name, and so on).
- `!` and the `BREAKING CHANGE:` footer go together. Breaking means a deployment, an API client,
  a pipeline or saved data needs someone to act.

The pull request title follows the same format and describes the change as a whole, in terms a
user or operator would recognise. Fill in the pull request template.

The title becomes a line in the changelog and the release notes, so write it for someone who has
never seen your branch: say what changed, with no ticket labels (`T1.1`), planning phases, branch
names or internal tool names. Titles that are not a Conventional Commit, and `test` and `style`
changes, are left out of the release notes. See `docs/releases/README.md`.

## How your pull request is merged

Media Lake is developed in a separate source repository, and every release replaces the
`v2-beta` tree with a snapshot of it. A pull request is therefore never merged on GitHub
directly:

1. A maintainer reviews and validates your pull request here, and may ask questions or request
   changes in the pull request.
2. Once it is accepted, the maintainer applies your change in the source repository, makes any
   adjustments the internal checks need, and tests it.
3. It ships in the next beta. The release commit on `v2-beta` lists you as a co-author, and the
   changelog entry links your pull request and credits you.
4. The maintainer closes your pull request with a link to the release that contains it.

If your change is adjusted on the way, the closing comment says what changed and why.

## Finding something to work on

Issues labelled `help wanted` or `good first issue` are a good start. Comment on the issue before
you begin, so effort is not duplicated.

## Code of conduct

This project has adopted the [Amazon Open Source Code of Conduct](https://aws.github.io/code-of-conduct).
See [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md), or contact opensource-codeofconduct@amazon.com
with any additional questions or comments.

## Licensing

See [`LICENSE.txt`](LICENSE.txt) for this project's licence (MIT No Attribution). By submitting a
pull request you confirm that your contribution is licensed under it. We may ask you to confirm
the licensing of your contribution.
