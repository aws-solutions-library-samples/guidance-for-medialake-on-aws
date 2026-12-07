# Echo (Rust)

Reference Rust pipeline node (ZIP). Echoes its input unchanged and returns a canonical-JSON SHA-256 digest of the payload, produced by the shared Rust node-middleware crate (byte-identical to the Python/JS middleware). Built x86_64 because the zip-build CodeBuild project is an x86_64 host that cannot cross-link arm64; arm64 Rust nodes must be packaging=container (built natively on the arm64 image project). Demonstrates the provided.al2023 + bootstrap zip path and the node error taxonomy.
