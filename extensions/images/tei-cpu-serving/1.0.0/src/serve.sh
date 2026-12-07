#!/bin/bash
# Verify the staged bundle, then serve it with text-embeddings-router behind a timing proxy
# (tei-cpu-serving 1.1.0).
#
# The bundle's trust anchor is MEDIALAKE_BUNDLE_DIGEST, the SHA-256 of the canonical
# `_bundle.json` (backend/src/models/runtime/state/bundle.py): compact JSON with sorted keys,
#   {"files":[{"path":"…","sha256":"…","size":N},…],"version":1}
# The image has bash and coreutils but no Python or jq, so the manifest is read with grep. A
# path the vetting rules allow has no quote or backslash, so the pattern below matches every
# entry exactly; a manifest it cannot read fully is refused.
#
# Refused (exit 1, no server): no digest, a manifest whose SHA-256 differs, any file missing,
# of another size or hash, any file present that the manifest does not list, a Python file.
set -euo pipefail

MODEL_DIR="${MEDIALAKE_MODEL_DIR:-/opt/ml/model}"
MANIFEST="$MODEL_DIR/_bundle.json"

fail() {
    echo "medialake: refusing to serve: $*" >&2
    exit 1
}

verify_bundle() {
    local want="${MEDIALAKE_BUNDLE_DIGEST:-}"
    [[ "$want" =~ ^[0-9a-f]{64}$ ]] || fail "MEDIALAKE_BUNDLE_DIGEST is not set to a SHA-256"
    [[ -f "$MANIFEST" ]] || fail "$MANIFEST is missing"
    local got
    got=$(sha256sum "$MANIFEST" | cut -d' ' -f1)
    [[ "$got" == "$want" ]] || fail "_bundle.json hashes to $got, not $want"

    local body entries listed=0
    body=$(cat "$MANIFEST")
    [[ "$body" == '{"files":['*'],"version":1}' ]] || fail "_bundle.json is not a version 1 manifest"
    entries=$(grep -oE '\{"path":"[^"\\]+","sha256":"[0-9a-f]{64}","size":[0-9]+\}' <<<"$body" || true)
    local rebuilt
    rebuilt='{"files":['$(paste -sd, <<<"$entries")'],"version":1}'
    [[ -z "$entries" || "$rebuilt" != "$body" ]] && fail "_bundle.json has entries this verifier cannot read"

    declare -A expected=()
    while IFS= read -r entry; do
        local path sha size
        path=$(sed -E 's/^\{"path":"([^"]+)".*/\1/' <<<"$entry")
        sha=$(sed -E 's/.*"sha256":"([0-9a-f]{64})".*/\1/' <<<"$entry")
        size=$(sed -E 's/.*"size":([0-9]+)\}$/\1/' <<<"$entry")
        case "/$path/" in */../*|*/./*|//*) fail "$path is not a normalized relative path" ;; esac
        local file="$MODEL_DIR/$path"
        [[ -f "$file" && ! -L "$file" ]] || fail "$path is missing"
        [[ "$(stat -c %s "$file")" == "$size" ]] || fail "$path is not $size bytes"
        [[ "$(sha256sum "$file" | cut -d' ' -f1)" == "$sha" ]] || fail "$path does not match its SHA-256"
        expected["$path"]=1
        listed=$((listed + 1))
    done <<<"$entries"

    while IFS= read -r -d '' file; do
        local rel="${file#"$MODEL_DIR"/}"
        [[ "$rel" == "_bundle.json" ]] && continue
        [[ -n "${expected[$rel]:-}" ]] || fail "$rel is not in the bundle manifest"
        case "$rel" in *.py) fail "$rel is a Python file" ;; esac
    done < <(find "$MODEL_DIR" -type f -print0)
    echo "medialake: bundle $want verified ($listed files)"
}

if [[ "${1:-}" == "--verify-only" ]]; then
    verify_bundle
    exit 0
fi
verify_bundle
# TEI on loopback; the proxy on 8080 is what SageMaker calls. If TEI exits, the proxy's /ping
# fails and SageMaker replaces the container.
text-embeddings-router --hostname 127.0.0.1 --port 8081 --json-output --model-id "$MODEL_DIR" &
exec python3 /opt/program/proxy.py
