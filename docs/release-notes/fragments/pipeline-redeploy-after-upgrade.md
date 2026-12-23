- **pipelines:** After an upgrade, redeploy every installed pipeline. A pipeline's node code is
  bundled when the pipeline is deployed, so a node fix in a new release does not reach an installed
  pipeline until you deploy it again (`POST /pipelines/{id}/deploy`). A fresh install, or an
  environment destroyed and deployed again, gets the new node code with no extra step.
