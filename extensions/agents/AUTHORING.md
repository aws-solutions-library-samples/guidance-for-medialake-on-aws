# Authoring an agent version

Read [`extensions/README.md`](../README.md) first.

## Files

```
extensions/agents/<id>/              # e.g. interface-agent
  README.md
  <version>/                         # bare semver — 1.1.1, not v1.1.1 (G5)
    agent-manifest.json              # name, version, runtime, entrypoint, port, endpoints
    release.yaml
    Dockerfile, src/, tests/, requirements.txt
```

## The shipped version is derived

`infra/hydration.py` picks the **highest version directory** under
`extensions/agents/<id>/` as the version a deployment builds and runs. The container
image tag equals that version. There is no hardcoded path or tag to update: add the
directory and the deployment moves.

That makes the version directory a decision: creating `1.2.0/` ships it. Create it
on a branch, run the agent's tests, and merge when it is ready.

## Walkthrough

Copy the previous version directory, set `version` in `agent-manifest.json` to the new
directory name, write `release.yaml` (`change_kind` per the delta), update `README.md`,
`make lint-extensions STRICT=1`, then `scripts/ci/node-suites.sh interface-agent`.
