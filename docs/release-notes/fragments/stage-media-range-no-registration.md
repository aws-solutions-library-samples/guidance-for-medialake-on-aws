- **nodes:** `stage-media-range` 2.0.0 removes the `registerAs` parameter and the `registered`
  output: a staged range is never registered as a representation of the asset. Every other
  parameter and output is unchanged, and 1.0.x stays as released. To move a custom pipeline to
  2.0.0, drop `registerAs` from the node's configuration and any reference to `registered`.
  The shipped live-source poster, transcript and vectors pipelines (1.0.3) already use 2.0.0.
