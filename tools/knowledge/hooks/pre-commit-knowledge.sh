#!/usr/bin/env bash
# Knowledge-base commit hook: keep the openwiki/ bundle accurate *as you commit*.
#
# Runs only when the commit stages files that can change what the docs describe (backend, layers,
# infra, contracts, extensions, frontend realtime/api) or the docs themselves. ~15 s.
#
#   * deterministic regions (API tables, structural facts, contract facts, indexes) are
#     REGENERATED and the result is added to the commit — the docs ride along with the code
#     change that made them necessary;
#   * validators and the prose reference check must pass;
#   * OpenWiki claims whose cited lines changed are REPORTED (authoring needs an agent — run
#     "update OpenWiki for this repository" in Kiro before pushing).
#
# Blocking by default. KNOWLEDGE_HOOK=warn reports only; KNOWLEDGE_HOOK=off skips it.
set -uo pipefail
[ "${KNOWLEDGE_HOOK:-on}" = "off" ] && exit 0
cd "$(git rev-parse --show-toplevel)"

staged=$(git diff --cached --name-only --diff-filter=ACMRD)
relevant=$(printf '%s\n' "$staged" | grep -E '^(backend/src/|layers/|infra/(stacks|constructs)/|contracts/|extensions/|frontend/src/(shared/realtime|shared/api|features/comments/api)/|\openwiki/|openwiki/|tools/knowledge/|\.agents/|\.kiro/|.*\.md$)' || true)
[ -z "$relevant" ] && exit 0

command -v uv >/dev/null 2>&1 || { echo "knowledge hook: uv not found; skipping (install uv to enable)"; exit 0; }
PY=(uv run --quiet --python 3.13 --with pyyaml --with jsonschema python)
quiet() { grep -vE 'warning: Ignoring|Installed|Downloading|Using CPython|Prepared|Resolved|Built|Creating virtual|DeprecationWarning' || true; }
fail=0
echo "knowledge hook: checking openwiki/ against staged changes…"

# 1. Regenerate deterministic regions and stage them with the commit.
dirty_before=$(git diff --name-only -- openwiki)
before=$(git diff -- openwiki | sha256sum)
"${PY[@]}" tools/knowledge/gen_api_docs.py 2>&1 | quiet >/dev/null
"${PY[@]}" tools/knowledge/gen_payload_examples.py 2>&1 | quiet >/dev/null
"${PY[@]}" tools/knowledge/refresh_structural_facts.py 2>&1 | quiet >/dev/null
"${PY[@]}" tools/knowledge/refresh_contract_facts.py 2>&1 | quiet >/dev/null
"${PY[@]}" tools/knowledge/generate_okf_indexes.py 2>&1 | quiet >/dev/null
"${PY[@]}" tools/knowledge/doc_placement.py refresh 2>&1 | quiet >/dev/null
after=$(git diff -- openwiki | sha256sum)
if [ "$before" != "$after" ]; then
    staged_now=()
    for f in $(git diff --name-only -- openwiki); do
        if printf '%s\n' "$dirty_before" | grep -qxF "$f"; then
            # The file already had unstaged edits of yours; staging it would sweep them in.
            echo "knowledge hook: $f regenerated but also has your unstaged edits — stage it yourself"
            fail=1
        else
            git add -- "$f"; staged_now+=("$f")
        fi
    done
    [ ${#staged_now[@]} -gt 0 ] && { echo "knowledge hook: regenerated and staged:"; printf '  %s\n' "${staged_now[@]}"; }
fi

# 2. Validators + prose references.
"${PY[@]}" tools/knowledge/validate_okf.py 2>&1 | quiet | tail -1 || fail=1
"${PY[@]}" tools/knowledge/check_source_refs.py 2>&1 | quiet | tail -1 || fail=1
"${PY[@]}" tools/knowledge/audit_okf_quality.py 2>&1 | quiet | tail -1 || fail=1
out=$("${PY[@]}" tools/knowledge/check_prose_refs.py 2>&1 | quiet) || { fail=1; printf '%s\n' "$out" | sed -n '1,30p'; }
out=$("${PY[@]}" tools/knowledge/doc_placement.py check 2>&1 | quiet) || { fail=1; printf '%s\n' "$out" | sed -n '1,20p'; }

# 3. OpenWiki claims (report; block only in strict mode — authoring needs an agent).
if command -v openwiki >/dev/null 2>&1; then
    if ! node tools/knowledge/openwiki_claims_check.mjs; then
        [ "${KNOWLEDGE_HOOK_CLAIMS:-warn}" = "block" ] && fail=1
        echo "knowledge hook: resolve stale claims before pushing (Kiro: \"update OpenWiki for this repository\")."
    fi
else
    echo "knowledge hook: openwiki not installed — claims not rechecked (npm install -g openwiki@0.7.1)."
fi

if [ "$fail" != "0" ]; then
    if [ "${KNOWLEDGE_HOOK:-on}" = "warn" ]; then
        echo "knowledge hook: FAILED (warn mode — commit allowed)"; exit 0
    fi
    echo "knowledge hook: FAILED — fix the above or set KNOWLEDGE_HOOK=warn for this commit."
    exit 1
fi
echo "knowledge hook: openwiki/ accurate."
exit 0
