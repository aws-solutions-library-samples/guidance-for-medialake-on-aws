//! Canonical-JSON cross-runtime conformance gate.
//!
//! Loads the shared vectors at `contracts/replay/canonical-json-vectors.json`
//! (the same file the Python and TypeScript suites assert against) and requires
//! this Rust serializer to reproduce every `canonical` string and `sha256`
//! byte-for-byte. A divergence here breaks every replay key — this is a hard
//! correctness boundary (AR-P2-4).

use std::path::PathBuf;

use medialake_node_middleware::canonical_json::{canonical_json, sha256_digest};
use serde_json::Value;

fn vectors_path() -> PathBuf {
    // tests/ -> crate root -> node-middleware-rust -> layers -> repo root
    let mut p = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    p.pop(); // layers/
    p.pop(); // repo root
    p.push("contracts");
    p.push("replay");
    p.push("canonical-json-vectors.json");
    p
}

#[test]
fn every_shared_vector_matches_byte_for_byte() {
    let path = vectors_path();
    let raw = std::fs::read_to_string(&path)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()));
    let doc: Value = serde_json::from_str(&raw).expect("valid vectors json");
    let vectors = doc
        .get("vectors")
        .and_then(Value::as_array)
        .expect("vectors array");
    assert!(!vectors.is_empty(), "no vectors loaded");

    for v in vectors {
        let name = v.get("name").and_then(Value::as_str).unwrap_or("<unnamed>");
        let input = v.get("input").expect("vector.input");
        let expected_canonical = v
            .get("canonical")
            .and_then(Value::as_str)
            .expect("vector.canonical");
        let expected_sha = v.get("sha256").and_then(Value::as_str).expect("vector.sha256");

        let got_canonical = canonical_json(input);
        assert_eq!(
            got_canonical, expected_canonical,
            "canonical mismatch for vector '{name}'"
        );

        let got_sha = sha256_digest(input);
        assert_eq!(got_sha, expected_sha, "sha256 mismatch for vector '{name}'");
    }
}
