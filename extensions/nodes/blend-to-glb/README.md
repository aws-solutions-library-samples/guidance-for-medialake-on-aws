# Blend to GLB (Blender)

Converts a Blender .blend scene to GLB (binary glTF 2.0) via headless Blender. The GLB is written as an execution-scoped intermediate artifact and forwarded as source_uri — chain model-proxy after this node to normalize it and register the viewing_proxy GLB + thumbnail representations.
