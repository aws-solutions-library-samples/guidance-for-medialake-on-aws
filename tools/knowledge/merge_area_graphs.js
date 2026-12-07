#!/usr/bin/env node
/**
 * Collision-safe merge for Graphify raw AST graphs.
 *
 * Graphify node `id` is NOT globally unique: backend alone currently has 64,432 nodes but only
 * 62,599 unique short IDs (`api_handler` repeats 27 times, `api_models` 25 times, etc.). A naïve
 * Map keyed by `id` silently collapses distinct domains and fabricates edges.
 *
 * This merger gives every node a stable qualified ID: area + source_file + original id + ordinal.
 * Edges are resolved conservatively, in this order:
 *   1. exact same source file,
 *   2. same code namespace (e.g. backend `src/assets/`),
 *   3. unique candidate within the same area,
 *   4. unique real candidate across all areas (enables backend -> layers/shared_utilities).
 * Ambiguous/missing targets become scoped unresolved nodes; they are NEVER linked arbitrarily.
 *
 * Usage: node merge_area_graphs.js <area1.json> <area2.json> ... --out <merged.json>
 */
const fs = require("fs");
const path = require("path");

const args = process.argv.slice(2);
const outIdx = args.indexOf("--out");
const out = outIdx >= 0 ? args[outIdx + 1] : ".graphify/merged-graph.json";
const inputs = args.filter((a, i) => a !== "--out" && i !== outIdx + 1 && !a.startsWith("--"));
if (inputs.length < 2) { console.error("Need >=2 area graph JSON inputs."); process.exit(2); }

const areaFromPath = p => (p.match(/([^/]+)\.json$/) || [null, p])[1];
const load = p => { const d=JSON.parse(fs.readFileSync(p,"utf8")); return {nodes:d.nodes||[],edges:d.edges||d.links||[]}; };
const clean = s => String(s || "").replace(/[^A-Za-z0-9_.\/-]+/g,"_");
function namespace(area, file) {
  const parts=String(file||"").split("/").filter(Boolean);
  if (area==="backend" && parts[0]==="src" && parts[1]) return `src/${parts[1]}`;
  if (area==="frontend" && parts[0]==="src" && parts[1]) return `src/${parts[1]}`;
  if (area==="layers" && parts[0]) return parts[0];
  if (area==="extensions" && parts[0]) return parts.slice(0,2).join("/");
  return parts[0] || "";
}
const key=(...x)=>x.join("\u0000");
const push=(m,k,v)=>{const a=m.get(k)||[];a.push(v);m.set(k,a);};

// Materialize every occurrence; never collapse by short id.
const nodes=[]; const graphs=[];
const byExact=new Map(), byAreaId=new Map(), byGlobalId=new Map(), byNamespaceId=new Map();
for (const p of inputs) {
  const area=areaFromPath(p), g=load(p); graphs.push({area,...g});
  const ord=new Map();
  for (const n of g.nodes) {
    const base=key(n.source_file||"<external>",n.id); const o=ord.get(base)||0;ord.set(base,o+1);
    const qid=`${area}:${clean(n.source_file||"<external>")}:${clean(n.id)}:${o}`;
    const q={...n,id:qid,original_id:n.id,area,namespace:namespace(area,n.source_file),occurrence:o};nodes.push(q);
    push(byExact,key(area,n.source_file||"",n.id),qid);
    push(byAreaId,key(area,n.id),qid);
    if(n.source_file) {
      push(byGlobalId,n.id,qid);
      push(byNamespaceId,key(area,namespace(area,n.source_file),n.id),qid);
    }
  }
}
const nodeById=new Map(nodes.map(n=>[n.id,n]));
const one=a=>a&&a.length===1?a[0]:null;
const unresolved=new Map();
function unresolvedNode(area, sourceFile, target, reason, candidateCount=0){
  const scope=namespace(area,sourceFile)||sourceFile||"external";const k=key(area,scope,target,reason);
  if(unresolved.has(k))return unresolved.get(k);
  const id=`unresolved:${area}:${clean(scope)}:${clean(target)}:${clean(reason)}`;
  const n={id,original_id:target,label:target,file_type:"unresolved",source_file:"",area,namespace:scope,resolution_status:reason,candidate_count:candidateCount};
  nodes.push(n);nodeById.set(id,n);unresolved.set(k,id);return id;
}
function resolveSource(area,e){
  const a=byExact.get(key(area,e.source_file||"",e.source));
  if(a&&a.length)return {id:a[0],method:a.length===1?"exact":"exact_ambiguous_first",candidates:a.length};
  const b=byAreaId.get(key(area,e.source));
  if(b&&b.length===1)return {id:b[0],method:"area_unique",candidates:1};
  return {id:unresolvedNode(area,e.source_file,e.source,"source_unresolved",b?b.length:0),method:"unresolved",candidates:b?b.length:0};
}
function resolveTarget(area,e){
  let a=byExact.get(key(area,e.source_file||"",e.target));
  if(a&&a.length===1)return {id:a[0],method:"same_file",candidates:1};
  const ns=namespace(area,e.source_file);
  a=byNamespaceId.get(key(area,ns,e.target));
  if(a&&a.length===1)return {id:a[0],method:"same_namespace",candidates:1};
  a=byAreaId.get(key(area,e.target));
  // Count only real definitions for area/global uniqueness.
  a=(a||[]).filter(id=>nodeById.get(id).source_file);
  if(a.length===1)return {id:a[0],method:"area_unique",candidates:1};
  const g=(byGlobalId.get(e.target)||[]).filter(id=>nodeById.get(id).source_file);
  if(g.length===1)return {id:g[0],method:"global_unique",candidates:1};
  const count=Math.max(a.length,g.length);
  return {id:unresolvedNode(area,e.source_file,e.target,count?"target_ambiguous":"target_missing",count),method:count?"ambiguous":"missing",candidates:count};
}

const links=[];let sourceAmbiguous=0,targetAmbiguous=0,targetMissing=0,crossArea=0,resolved=0;
const crossSamples=[];
for(const g of graphs){
  for(const e of g.edges){
    const s=resolveSource(g.area,e),t=resolveTarget(g.area,e);if(s.candidates>1)sourceAmbiguous++;
    if(t.method==="ambiguous")targetAmbiguous++;if(t.method==="missing")targetMissing++;
    const sn=nodeById.get(s.id),tn=nodeById.get(t.id);const realTarget=tn&&tn.file_type!=="unresolved";
    if(realTarget)resolved++;
    if(realTarget&&sn&&sn.area!==tn.area){crossArea++;if(crossSamples.length<15)crossSamples.push(`${sn.original_id} (${sn.area}:${sn.source_file}) --${e.relation||e.type}--> ${tn.original_id} (${tn.area}:${tn.source_file})`);}
    links.push({...e,source:s.id,target:t.id,original_source:e.source,original_target:e.target,source_resolution:s.method,target_resolution:t.method});
  }
}

const merged={directed:true,multigraph:true,graph:{generator:"merge_area_graphs.js",identity:"area+source_file+original_id+ordinal",areas:graphs.map(g=>g.area)},nodes,links};
fs.mkdirSync(path.dirname(out),{recursive:true});fs.writeFileSync(out,JSON.stringify(merged));
console.log(`Merged ${inputs.length} area graphs -> ${nodes.length} nodes, ${links.length} edges`);
console.log(`  real target resolved: ${resolved}/${links.length}; unresolved nodes: ${unresolved.size}`);
console.log(`  ambiguous targets: ${targetAmbiguous}; missing targets: ${targetMissing}; ambiguous sources: ${sourceAmbiguous}`);
console.log(`  CROSS-AREA resolved edges: ${crossArea}`);
for(const s of crossSamples)console.log("    "+s);
console.log(`Wrote ${out}`);
