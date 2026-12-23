#!/usr/bin/env node
/**
 * Emit a per-domain fact sheet from CODE (not docs), for authoring OKF domain concepts.
 * For each backend/src/<domain>: lists api routes, workers, domain/ modules, whether it has an
 * events.py, and (from the merged graph if present) its cross-area import targets.
 *
 * Usage: node domain_facts.js [domain]   # omit to list all
 */
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const SRC = path.join(REPO, "backend/src");

const CANON = ["assets","audit","nodes","indexes","connectors","pipelines","permissions","teams",
  "users","tenants","integrations","config","me","agents","entities","prompts","templates","schema",
  "media","search","dashboard","reviews","collections","platform_ops","models"];

function ls(dir) { try { return fs.readdirSync(dir); } catch { return []; } }
function exists(p) { try { fs.accessSync(p); return true; } catch { return false; } }

function domainFacts(d) {
  const base = path.join(SRC, d);
  const routes = ls(path.join(base, "api/routes")).filter(f => f.endsWith(".py") && f !== "__init__.py");
  const workers = ls(path.join(base, "workers")).filter(f => exists(path.join(base, "workers", f, "handler.py")));
  const domainMods = ls(path.join(base, "domain")).filter(f => f.endsWith(".py") && f !== "__init__.py");
  const hasEvents = exists(path.join(base, "domain/events.py"));
  const hasHandler = exists(path.join(base, "api/handler.py"));
  const infraMods = ls(path.join(base, "infra")).filter(f => f.endsWith(".py") && f !== "__init__.py");
  return { domain: d, present: exists(base), hasHandler, routes, workers,
           domainModules: domainMods, infraModules: infraMods, hasEvents };
}

const target = process.argv[2];
const list = target ? [target] : CANON;
const out = {};
for (const d of list) out[d] = domainFacts(d);
console.log(JSON.stringify(out, null, 2));
