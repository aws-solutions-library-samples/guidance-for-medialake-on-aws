# 3D Model Proxy & Thumbnail (GLB)

Loads a source 3D model (OBJ, glTF, GLB, PLY, STL, OFF) via trimesh and produces a normalized GLB (binary glTF 2.0) delivery proxy — the web-native format for <model-viewer>/three.js — plus a square WebP thumbnail rendered with a headless software rasterizer (no GPU). Both renditions are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Proprietary authoring formats (FBX, USD/USDZ, BLEND) fail with a clear error.
