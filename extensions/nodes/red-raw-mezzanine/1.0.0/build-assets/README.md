# Bring-your-own REDline

This directory is the Docker `COPY` source for REDline when nothing has been
staged for the deployment. It is deliberately (almost) empty and is committed so
the image builds everywhere; the resulting image records `NOT_INSTALLED` and the
node fails fast with instructions.

Do NOT commit a REDline installer here. RED's Software License Agreement
(Exhibit A lists REDLINE) licenses the customer to install and use REDline in
their own production pipeline and forbids distributing "the RED Software or any
copy thereof" to third parties — which a public repository, or an image built
from it, would be.

To enable RED support in a deployment, stage the installer in S3 and publish
its URI in SSM as described in `../README.md`. The pipeline-node image build
downloads it into `.build-assets/red-raw-mezzanine/` at build time and passes
that directory as `BUILD_ASSETS_DIR` instead of this one.
