#!/usr/bin/env node
/**
 * Build /tmp/domain_enrichment.json: per-domain verified facts beyond structure —
 *  - emits: event class names from backend/src/<d>/domain/events.py (AST-free regex on class defs)
 *  - consumes_cdk: detail_type subscriptions from the domain's CDK service stack
 *  - shared_imports: resolved shared_utilities modules imported (from merged graph, /tmp/domain_shared_imports.json)
 *
 * These are EXTRACTED facts: class definitions, CDK rule patterns, resolved graph edges.
 * Docstrings are never read.
 */
import fs from "fs";
import path from "path"; import { fileURLToPath } from "url";
const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

const CANON = ["assets","audit","nodes","indexes","connectors","pipelines","permissions","teams",
  "users","tenants","integrations","config","me","agents","entities","prompts","templates","schema",
  "media","search","dashboard","reviews","collections","platform_ops","models"];

// domain -> CDK stack file (verified names in infra/stacks/)
const STACK = {
  assets: "asset_service_stack.py", audit: "audit_service_stack.py",
  collections: "collections_service_stack.py", config: "config_service_stack.py",
  connectors: "connector_service_stack.py", entities: "entity_service_stack.py",
  pipelines: "pipelines_service_stack.py", reviews: "review_service_stack.py",
  search: "search_service_stack.py", templates: "templates_service_stack.py",
  users: "users_service_stack.py",
};

function emitsOf(d) {
  const f = path.join(REPO, "backend/src", d, "domain/events.py");
  try {
    const src = fs.readFileSync(f, "utf8");
    return [...src.matchAll(/^class ([A-Za-z0-9_]+)/gm)].map(m => m[1]);
  } catch { return []; }
}

function consumesOf(d) {
  const sf = STACK[d];
  if (!sf) return [];
  try {
    const src = fs.readFileSync(path.join(REPO, "infra/stacks", sf), "utf8");
    const out = new Set();
    for (const m of src.matchAll(/detail_type\s*=\s*\[(.*?)\]/gs)) {
      for (const s of m[1].matchAll(/["']([^"']+)["']/g)) out.add(s[1]);
      for (const s of m[1].matchAll(/EventTypes\.([A-Z_]+)/g)) out.add("schema:" + s[1]);
      for (const s of m[1].matchAll(/ConsumedEvents\.([A-Z_]+)/g)) out.add("const:" + s[1]);
    }
    return [...out].filter(x => !/^s$/.test(x));
  } catch { return []; }
}

let sharedImports = {};
try { sharedImports = JSON.parse(fs.readFileSync("/tmp/domain_shared_imports.json", "utf8")); } catch {}

const out = {};
for (const d of CANON) {
  out[d] = { emits: emitsOf(d), consumes_cdk: consumesOf(d), shared_imports: sharedImports[d] || [] };
}
fs.writeFileSync("/tmp/domain_enrichment.json", JSON.stringify(out, null, 1));
console.log("Wrote /tmp/domain_enrichment.json for", Object.keys(out).length, "domains");
