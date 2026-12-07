# echo-java 1.0.0 is not built or deployed

A node version is built if and only if its `node-manifest.json` carries a `build` block
(`layers/build_config/node_registry.py`). The block was moved out of the manifest into
`build.disabled.json` in this directory, so the Java source, Gradle files and handler stay
in the repo but no Java Lambda is built, and the pipeline-node build no longer needs a JDK
for this node.

To re-enable, copy the `build` object from `build.disabled.json` back into
`node-manifest.json` (after the `runtime` key), delete `build.disabled.json` and this file,
and remove the skip on `test_reference_java_node_is_registered_and_consistent` in
`infra/tests/test_pipeline_node_manifest_consistency.py`.

Until then the catalog still lists the node (a manifest without a `build` block is seeded
with no artifact), so do not use it in a pipeline: it has no Lambda to run.
