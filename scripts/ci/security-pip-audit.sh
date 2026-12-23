#!/usr/bin/env bash
# pip-audit over every tracked *requirements*.txt, for the scheduled security:pip-audit job
# (.gitlab/ci/security-scan.yml). Writes one JSON report per file plus
# security-reports/pip-audit-summary.txt listing each advisory that has a fix version.
#
# A file whose every requirement is pinned (`==`) is audited as written (--no-deps
# --disable-pip): fast, and nothing is installed. A file with any unpinned line cannot
# be audited that way, so pip-audit resolves it first (slower; it downloads, it does not
# install into this environment).
#
# Exit status: 0 when no file has an advisory and every file was audited, else 1.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="$REPO_ROOT/security-reports"
mkdir -p "$OUT"
cd "$REPO_ROOT" || exit 2

status=0
: > "$OUT/pip-audit-summary.txt"
while IFS= read -r req; do
    [ -n "$req" ] || continue
    report="$OUT/pip-audit-$(printf '%s' "$req" | tr '/' '_' | sed 's/\.txt$//').json"
    echo "== $req"
    if grep -vE '^[[:space:]]*(#|$|-)' "$req" | grep -vq '=='; then
        mode=(--requirement "$req")
    else
        mode=(--requirement "$req" --no-deps --disable-pip)
    fi
    pip-audit "${mode[@]}" --progress-spinner off --format json --output "$report"
    rc=$?
    [ "$rc" -eq 0 ] || status=1
    if [ -s "$report" ]; then
        python3 "$REPO_ROOT/scripts/ci/pip-audit-fixable.py" "$req" "$report" \
            | tee -a "$OUT/pip-audit-summary.txt"
    else
        echo "$req: not audited (pip-audit exit $rc)" | tee -a "$OUT/pip-audit-summary.txt"
    fi
done < <(git ls-files '*requirements*.txt')

echo "pip-audit advisories with a fix: $(grep -c ' fix: ' "$OUT/pip-audit-summary.txt" || true)"
exit "$status"
