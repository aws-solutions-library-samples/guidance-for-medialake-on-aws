#!/usr/bin/env bash
# Knowledge base (openwiki/) — one entrypoint for CI, the local hook and humans.
#
#   tools/knowledge/knowledge.sh check     # fail on ANY drift; never writes (CI gate, hook)
#   tools/knowledge/knowledge.sh refresh   # regenerate every deterministic region in place
#   tools/knowledge/knowledge.sh claims    # OpenWiki claims recheck only
#
# Deterministic regions (all marker/line scoped; curated prose is never rewritten):
#   * API tables              gen_api_docs.py              <!-- generated:api:* -->
#   * payload examples        gen_payload_examples.py      <!-- generated:examples:* -->
#   * structural facts        refresh_structural_facts.py  <!-- generated:facts:* --> + provenance
#   * contract facts          refresh_contract_facts.py    schema-derived bullet lines
#   * indexes                 generate_okf_indexes.py      index.md files
#   * documentation map       doc_placement.py             openwiki/indexes/documentation-map.md
# Validators: validate_okf.py, check_source_refs.py, audit_okf_quality.py, check_prose_refs.py.
# Claims: openwiki_claims_check.mjs (needs `openwiki` on PATH). A missing openwiki FAILS the
# check, so stale claims are not found only in CI; KNOWLEDGE_REQUIRE_OPENWIKI=0 is the explicit
# opt-out for an environment that cannot install it (the claims are then reported NOT checked).
# The checker finds OpenWiki's store module from that same binary; if it cannot, it says so and fails.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
MODE="${1:-check}"
PY=(uv run --quiet --python 3.13 --with pyyaml --with jsonschema python)
quiet() { grep -vE 'warning: Ignoring|Installed|Downloading|Using CPython|Prepared|Resolved|Built|Creating virtual|DeprecationWarning' || true; }
fail=0
claims_skipped=0
step() { printf '\n── %s\n' "$1"; }
OPENWIKI_INSTALL="npm install -g openwiki@0.7.1"
CLAIMS_NOT_CHECKED="WARNING: OpenWiki claims were NOT checked (openwiki not installed); CI will check them. Install: $OPENWIKI_INSTALL"

run_claims() {
    step "OpenWiki claims recheck"
    if ! command -v "${OPENWIKI_BIN:-openwiki}" >/dev/null 2>&1; then
        if [ "${KNOWLEDGE_REQUIRE_OPENWIKI:-1}" != "0" ]; then
            echo "openwiki is not installed, so the claims cannot be checked: $OPENWIKI_INSTALL"
            echo "(Only where it cannot be installed: KNOWLEDGE_REQUIRE_OPENWIKI=0 skips the claims, and CI still checks them.)"
            return 1
        fi
        claims_skipped=1
        echo "$CLAIMS_NOT_CHECKED"; return 0
    fi
    if [ "${KNOWLEDGE_CLAIMS_MODE:-block}" = "warn" ]; then
        node tools/knowledge/openwiki_claims_check.mjs --warn
    else
        node tools/knowledge/openwiki_claims_check.mjs
    fi
}

regenerate() {
    step "Regenerate deterministic regions"
    "${PY[@]}" tools/knowledge/gen_api_docs.py 2>&1 | quiet | tail -1
    "${PY[@]}" tools/knowledge/gen_payload_examples.py 2>&1 | quiet | tail -1
    "${PY[@]}" tools/knowledge/refresh_structural_facts.py 2>&1 | quiet | tail -1
    "${PY[@]}" tools/knowledge/refresh_contract_facts.py 2>&1 | quiet | tail -1
    "${PY[@]}" tools/knowledge/generate_okf_indexes.py 2>&1 | quiet | tail -1
    "${PY[@]}" tools/knowledge/doc_placement.py refresh 2>&1 | quiet | tail -1
    # The release tooling is maintainer-only: the public tree has no tools/release/.
    if [ -f tools/release/release_notes.py ]; then
        "${PY[@]}" tools/release/release_notes.py index 2>&1 | quiet | tail -1
    fi
}

validate() {
    step "Validate"
    "${PY[@]}" tools/knowledge/validate_okf.py 2>&1 | quiet | tail -1 || fail=1
    "${PY[@]}" tools/knowledge/check_source_refs.py 2>&1 | quiet | tail -1 || fail=1
    "${PY[@]}" tools/knowledge/audit_okf_quality.py 2>&1 | quiet | tail -1 || fail=1
    "${PY[@]}" tools/knowledge/check_prose_refs.py 2>&1 | quiet | sed -n '1,40p' || fail=1
    # One documentation home: no Markdown outside the allowed homes, no removed trees.
    "${PY[@]}" tools/knowledge/doc_placement.py check 2>&1 | quiet | sed -n '1,30p' || fail=1
    # Release pages in docs/releases/ (placeholders, version/date, mandatory sections), the index,
    # fragment shape, and no internal references in anything published.
    if [ -f tools/release/release_notes.py ]; then
        "${PY[@]}" tools/release/release_notes.py check-all 2>&1 | quiet | tail -5 || fail=1
    fi
}

case "$MODE" in
    refresh)
        regenerate
        validate
        run_claims || true
        step "Changed"
        git status --porcelain -- openwiki $( [ -d docs/releases ] && echo docs/releases ) | sed 's/^/  /' || true
        exit "$fail"
        ;;
    check)
        # Regenerate into the working tree, then require it to be a no-op. Any diff means the
        # committed docs disagree with the code. The tree is restored either way.
        stash_needed=0
        if ! git diff --quiet -- openwiki; then
            echo "Uncommitted openwiki changes present; checking them as-is (they will not be discarded)."
            stash_needed=1
        fi
        before=$(git diff -- openwiki | sha256sum)
        regenerate
        after=$(git diff -- openwiki | sha256sum)
        if [ "$before" != "$after" ]; then
            step "DRIFT: generated regions differ from the code"
            git -P diff --stat -- openwiki | tail -20
            if [ "$stash_needed" = "0" ]; then git checkout -- openwiki; fi
            echo "Fix: tools/knowledge/knowledge.sh refresh && commit the result"
            fail=1
        fi
        validate
        run_claims || fail=1
        if [ "$fail" = "0" ] && [ "$claims_skipped" = "1" ]; then
            step "Knowledge base is accurate, except: $CLAIMS_NOT_CHECKED"
        elif [ "$fail" = "0" ]; then
            step "Knowledge base is accurate."
        else
            step "Knowledge base check FAILED."
        fi
        exit "$fail"
        ;;
    claims)
        run_claims
        ;;
    *)
        echo "usage: $0 {check|refresh|claims}"; exit 2
        ;;
esac
