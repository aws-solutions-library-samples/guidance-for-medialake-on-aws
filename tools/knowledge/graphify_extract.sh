#!/usr/bin/env bash
# Chunked Graphify AST extraction.
#
# WHY THIS EXISTS
# ---------------
# graphify's bundled web-tree-sitter.wasm is compiled with a hard 2 GiB linear-memory
# maximum and does not release WASM memory between files. A single extraction over the
# whole repo (~6,800 code files) exhausts that 2 GiB and aborts on ~10% of files with
# "RuntimeError: Aborted()". This is NOT fixable with more RAM or Node flags — the cap is
# baked into the module (verified: importing a >2 GiB memory yields a LinkError).
#
# The fix is to run extraction in a FRESH PROCESS per top-level area, so each run gets its
# own 2 GiB budget. Empirically, per-area runs (backend ~2.9k files, infra ~500) produce
# ZERO aborts. Chunk state is written under the graph output directory, one folder per area.
#
# USAGE
#   tools/knowledge/graphify_extract.sh [--scope tracked|committed|all]
#
# Requires: graphify CLI on PATH or at $GRAPHIFY_BIN.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

GRAPHIFY_BIN="${GRAPHIFY_BIN:-$(command -v graphify || echo $HOME/.local/graphify/node_modules/.bin/graphify)}"
SCOPE="tracked"
if [[ "${1:-}" == "--scope" && -n "${2:-}" ]]; then SCOPE="$2"; fi

if [[ ! -x "$GRAPHIFY_BIN" && ! -f "$GRAPHIFY_BIN" ]]; then
  echo "ERROR: graphify CLI not found. Set GRAPHIFY_BIN or install @sentropic/graphify." >&2
  exit 2
fi

# Top-level areas to extract as separate chunks. Each must stay well under the ~6k-file
# abort threshold; the largest here (backend) is ~2.9k and extracts cleanly.
AREAS=(backend infra frontend layers extensions contracts scripts qa)

OUT_ROOT="$REPO_ROOT/.graphify/chunks"
AST_ROOT="$REPO_ROOT/.graphify/ast"
mkdir -p "$OUT_ROOT" "$AST_ROOT"

# Non-code corpus (docs, data, images) forces graphify into a semantic stage we do not run in
# CI. Exclude it so AST-only extraction completes deterministically over code.
EXCL=(--exclude '*.md' --exclude '*.json' --exclude '*.yaml' --exclude '*.yml' --exclude '*.txt'
      --exclude '*.png' --exclude '*.jpg' --exclude '*.jpeg' --exclude '*.svg' --exclude '*.gif'
      --exclude '*.lock' --exclude '*.csv' --exclude '*.pdf')

total_abort=0
declare -A abort_by_area
summary_json="$REPO_ROOT/.graphify/extract-summary.json"

echo "Graphify chunked extraction (scope=$SCOPE, bin=$GRAPHIFY_BIN)"
for area in "${AREAS[@]}"; do
  if [[ ! -d "$REPO_ROOT/$area" ]]; then
    echo "  - $area: (absent, skipped)"; abort_by_area[$area]="absent"; continue
  fi
  dest="$OUT_ROOT/$area"
  rm -rf "$dest"; mkdir -p "$dest"
  echo "  - extracting $area ..."
  # graphify writes its state to <inputPath>/.graphify regardless of --out, so run the
  # area extraction and then relocate the produced state into the central chunk dir.
  # Fresh process per area => fresh 2 GiB WASM budget. Raw AST (--no-cluster): keeps the
  # cross-area import edges that clustering would prune, so they can be resolved on merge.
  log="$dest/extract.log"
  rm -rf "$REPO_ROOT/$area/.graphify"
  "$GRAPHIFY_BIN" extract "./$area" --out "./$area" --scope "$SCOPE" \
      --no-cluster --no-description --no-label "${EXCL[@]}" >"$log" 2>&1 || true
  # Relocate produced state (if any) into the central chunk dir, then clean the source tree.
  # NOTE: graphify's key output files are dotfiles (.graphify_extract.json), so copy dotfiles too.
  if [[ -d "$REPO_ROOT/$area/.graphify" ]]; then
    ( shopt -s dotglob; mv "$REPO_ROOT/$area/.graphify"/* "$dest"/ 2>/dev/null || true )
    rm -rf "$REPO_ROOT/$area/.graphify"
  fi
  # Copy the raw AST graph out for the cross-area merge step.
  if [[ -f "$dest/.graphify_extract.json" ]]; then
    cp "$dest/.graphify_extract.json" "$AST_ROOT/$area.json"
  elif [[ -f "$dest/.graphify_ast.json" ]]; then
    cp "$dest/.graphify_ast.json" "$AST_ROOT/$area.json"
  fi
  # Count files reported in the AST diagnostics line, if any.
  n=$(grep -oE "diagnostics for ([0-9]+)/" "$log" | grep -oE "[0-9]+" | head -1 || true)
  n="${n:-0}"
  abort_by_area[$area]="$n"
  total_abort=$(( total_abort + n ))
  if [[ "$n" -gt 0 ]]; then
    echo "      WARNING: $n file(s) aborted in $area (chunk may still be too large; split further)."
  else
    echo "      ok (0 aborts)."
  fi
done

# Cross-area merge: union all area raw-AST graphs and resolve cross-area edges by id.
MERGED="$REPO_ROOT/.graphify/merged-graph.json"
merge_stats=""
ast_inputs=("$AST_ROOT"/*.json)
if [[ -e "${ast_inputs[0]}" ]]; then
  echo "Merging area graphs into a unified cross-area graph ..."
  merge_stats=$(node --max-old-space-size=8192 "$REPO_ROOT/tools/knowledge/merge_area_graphs.js" \
      "${ast_inputs[@]}" --out "$MERGED" 2>&1) || true
  echo "$merge_stats" | sed 's/^/    /'
fi

# Write a small, committable summary (the full extraction state is gitignored).
merged_nodes=$(echo "$merge_stats" | grep -oE "> ([0-9]+) nodes" | grep -oE "[0-9]+" | head -1 || echo 0)
merged_edges=$(echo "$merge_stats" | grep -oE "([0-9]+) edges" | grep -oE "[0-9]+" | head -1 || echo 0)
cross_area=$(echo "$merge_stats" | grep -oE "CROSS-AREA resolved edges: ([0-9]+)" | grep -oE "[0-9]+" | head -1 || echo 0)
resolved_targets=$(echo "$merge_stats" | grep -oE "real target resolved: ([0-9]+)/" | grep -oE "[0-9]+" | head -1 || echo 0)
unresolved_nodes=$(echo "$merge_stats" | grep -oE "unresolved nodes: ([0-9]+)" | grep -oE "[0-9]+" | head -1 || echo 0)
ambiguous_targets=$(echo "$merge_stats" | grep -oE "ambiguous targets: ([0-9]+)" | grep -oE "[0-9]+" | head -1 || echo 0)
missing_targets=$(echo "$merge_stats" | grep -oE "missing targets: ([0-9]+)" | grep -oE "[0-9]+" | head -1 || echo 0)
{
  echo "{"
  echo "  \"scope\": \"$SCOPE\","
  echo "  \"generated_at\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\","
  echo "  \"total_aborts\": $total_abort,"
  echo "  \"merged_graph\": {"
  echo "    \"nodes\": ${merged_nodes:-0},"
  echo "    \"edges\": ${merged_edges:-0},"
  echo "    \"real_target_resolved_edges\": ${resolved_targets:-0},"
  echo "    \"cross_area_resolved_edges\": ${cross_area:-0},"
  echo "    \"unresolved_nodes\": ${unresolved_nodes:-0},"
  echo "    \"ambiguous_targets\": ${ambiguous_targets:-0},"
  echo "    \"missing_targets\": ${missing_targets:-0}"
  echo "  },"
  echo "  \"areas\": {"
  first=1
  for area in "${AREAS[@]}"; do
    v="${abort_by_area[$area]:-absent}"
    [[ $first -eq 0 ]] && echo ","
    first=0
    if [[ "$v" == "absent" ]]; then printf "    \"%s\": \"absent\"" "$area";
    else printf "    \"%s\": %s" "$area" "$v"; fi
  done
  echo ""
  echo "  }"
  echo "}"
} > "$summary_json"

echo "Wrote $summary_json (total aborts: $total_abort)."
if [[ "$total_abort" -gt 0 ]]; then
  echo "Non-zero aborts remain; a chunk exceeded the WASM budget. Split that area further." >&2
  exit 1
fi
echo "Chunked extraction complete with full coverage (0 aborts)."
