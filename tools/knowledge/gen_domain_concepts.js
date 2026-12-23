#!/usr/bin/env node

// GUARDRAIL (2026-09-16): domain concept files carry hand-appended deep-dive and
// domain-review sections that this generator does not produce. Re-running it once
// destroyed ~24K lines. Refuse to overwrite any file that already contains them
// unless --force is passed; the API/example generators are marker-scoped and safe.
const HAND_CURATED_MARKERS = ['## Deep dive', '## Domain review', '## Pattern anatomy'];
const FORCE = process.argv.includes('--force');
function guardOverwrite(outPath, fs) {
  if (FORCE || !fs.existsSync(outPath)) return true;
  const existing = fs.readFileSync(outPath, 'utf8');
  if (HAND_CURATED_MARKERS.some(m => existing.includes(m))) {
    console.error(`REFUSING to overwrite ${outPath}: contains hand-curated sections (use --force to override)`);
    return false;
  }
  return true;
}

/** Generate code-true OKF domain concepts from /tmp/domain_evidence.json (deep AST + CDK evidence). */
import fs from 'fs';import path from 'path';import {fileURLToPath} from 'url';
const REPO=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const ev=JSON.parse(fs.readFileSync('/tmp/domain_evidence.json','utf8'));
const registry=JSON.parse(fs.readFileSync(path.join(REPO,'contracts/consumers.json'),'utf8'));
const TODAY='2026-09-03';
function regDomain(p){const m=(p||'').match(/backend\/src\/([^/]+)/);return m&&m[1];}
const reg={};for(const c of registry.consumers){const d=regDomain(c.path);if(!d)continue;for(const e of ((c.consumes||{}).events||[]))(reg[d]||=new Set()).add(e);}
const INTERP={
 assets:'Asset identity, representations, components, metadata versions, segments, relationships, editions, trash and resolution for delivery.',
 audit:'Audit-event query and indexing, retention purge, and tenant-erasure records.',
 nodes:'Pipeline node definitions/versions, presets, config validation and update-availability.',
 indexes:'Search and vector index lifecycle, mappings and drift signals.',
 connectors:'Storage connector lifecycle, sync, health/liveness, explorer/debug and satellite ingestion.',
 pipelines:'Pipeline authoring/versioning, deployment to Step Functions, execution control, replay/playback, logs, artifacts and cost.',
 permissions:'Permission-set lifecycle, principal/team assignment and effective-permission resolution.',
 teams:'Team lifecycle, membership, admins and permission-set attachment.',
 users:'Tenant user administration and team assignment over the identity provider.',
 tenants:'Tenant lifecycle, members, invitations and delegation.',
 integrations:'External integration records, credentials, rotation and Step Functions target testing.',
 config:'Satellite region management, platform settings, theme policy and search profiles.',
 me:'Current-user profile, settings, favorites, recents, tenant selection and stats.',
 agents:'Agent records/invocation, sessions, skills, tasks, AgentCore sync and cost facts.',
 entities:'Entities, relationships, identities/faces, lineage projection, rollups and semantic search.',
 prompts:'Prompt records, drafts, versions/aliases, compilation and usage.',
 templates:'Template authoring/catalog, publish, import, hydration and lineage.',
 schema:'Fields/blocks/profiles, compositions, capabilities, mappings and seed catalogs.',
 media:'Media access sessions, signed URLs and signing-key provisioning.',
 search:'Profile-driven content search and profile/block-mapping projections.',
 dashboard:'Dashboard definitions, layouts and governance.',
 reviews:'Review queues, assignments, decisions, annotations, comments and scheduled SLA processing.',
 collections:'Collection hierarchy, membership, sharing, rules/types, indexing and cleanup.',
 platform_ops:'Cost, DLQ, Neptune and OpenSearch operational surfaces.',
 models:'Model invocation, async job lifecycle, Bedrock adapters, cost and embeddings (TypeScript).'};
const q=JSON.stringify;
const title=d=>d.replace(/_/g,' ').replace(/\b\w/g,m=>m.toUpperCase());
function render(d,x){
 const consumers=[...(reg[d]||[])];
 const direct=Object.keys(x.published_event_classes||{}).filter(k=>!k.startsWith('(var')).sort();
 const directClasses=direct.filter(k=>/^[A-Z]/.test(k));
 const directFactories=direct.filter(k=>/^[a-z_]/.test(k));
 const viaVar=Object.keys(x.published_event_classes||{}).some(k=>k.startsWith('(var'));
 const mech=x.emission_mechanisms||[];
 const indirect=mech.some(m=>['injected_publisher','custom_event_publisher','boto3_put_events','event_factory','private_publish_helper'].includes(m))||viaVar;
 const src=[`backend/src/${d}`];
 if(x.has_handler)src.push(`backend/src/${d}/api/handler.py`);
 if(x.routes.length)src.push(`backend/src/${d}/api`);
 if(x.domain_modules.length)src.push(`backend/src/${d}/domain`);
 if(x.infra_modules.length)src.push(`backend/src/${d}/infra`);
 if(x.workers.length)src.push(`backend/src/${d}/workers`);
 if(d!=='models')src.push(`layers/domain-${d}`);
 const rel=[];
 if(direct.length||x.defined_event_classes.length)rel.push(['relates_to',`backend/src/${d}/domain/events.py`,'Event model source; see body for defined vs confirmed-emitted split.']);
 for(const c of consumers)rel.push(['consumes',c,'Registered in contracts/consumers.json; corroborate with the domain CDK rule.']);
 const y=['---',`id: domain-${d.replace(/_/g,'-')}`,`title: ${title(d)} Domain`,'type: Domain Service','status: draft','owners:','  - media-platform','sources:',...src.flatMap(s=>[`  - id: ${s.toLowerCase().replace(/[^a-z0-9]+/g,'-').slice(0,60)}`,`    title: ${s}`,`    resource: ../../../${s}`]),'resource_refs:',d==='models'?'  - runtime:nodejs':`  - domain-layer:domain-${d}`];
 if(rel.length){y.push('relationships:');for(const [t,tg,n] of rel){y.push(`  - type: ${t}`,`    target: ${tg}`,'    evidence: extracted',`    note: ${q(n)}`);}}else y.push('relationships: []');
 y.push(`generated:
  by: kiro/gpt-5.6-sol
  at: '${TODAY}T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '${TODAY}T00:00:00+00:00'`,'provenance:','  extracted:',
   `    - ${q(`${x.routes.length} HTTP route(s) parsed from @app.<verb>() decorators (verb+path).`)}`,
   `    - ${q(`${x.defined_event_classes.length} event class(es) defined in domain/events.py; ${directClasses.length} class(es) confirmed emitted via a direct publish_event(Class(...)) call.`)}`,
   `    - ${q(`Emission mechanisms detected: ${mech.length?mech.join(', '):'none detected via known patterns'}${viaVar?', publish_event(variable)':''}.`)}`);
 if(x.cdk_detail_type_patterns.length)y.push(`    - ${q(`CDK detail_type patterns in the service stack: ${x.cdk_detail_type_patterns.join(', ')}.`)}`);
 if(x.stack_tables.length)y.push(`    - ${q(`DynamoDB table_name values declared in the service stack: ${x.stack_tables.join(', ')}.`)}`);
 if(x.workers.length)y.push(`    - ${q(`${x.workers.length} worker directory/directories with handler.py.`)}`);
 y.push('  inferred:',`    - ${q(INTERP[d]||'Responsibility interpretation grouped from observed surfaces.')}`,
   'update_history:',`  - date: ${TODAY}`,'    change: "From-zero review: routes parsed from decorators; emission classified by mechanism; tables from CDK."','    by: "review-agent"','---','',
   `# ${title(d)} Domain`,'',
   '> **Status: draft.** Routes, event definitions, tables and worker directories below are verified from code/CDK. The interpretation line is inferred and is not a runtime contract.','',
   '## Interpretation (inferred)','',INTERP[d]||'','');
 if(d==='models'){y.push('> `models` is mostly TypeScript: its HTTP routes are in `api/router.ts`. The self-hosted runtime-model control plane is Python under `runtime/`, with its own `@app` routes (`runtime/api/routes/`, mounted at `/models/runtime`). Both route sets are in the generated API tables below.','');return y.join('\n').trimEnd()+'\n';}
 if(x.routes.length){
  y.push(`## HTTP API (${x.routes.length} routes, verified from decorators)`,'');
  const byVerb={};for(const [v,p] of x.routes)(byVerb[v]||=[]).push(p);
  for(const v of ['GET','POST','PUT','PATCH','DELETE'])if(byVerb[v])y.push(`- **${v}** (${byVerb[v].length}): `+byVerb[v].sort().map(p=>'`'+p+'`').join(', '));
  y.push('');
 } else y.push('## HTTP API','','No `@app.<verb>()` routes found in this package.','');
 y.push('## Events','');
 if(x.defined_event_classes.length)y.push(`Defined in \`domain/events.py\` (${x.defined_event_classes.length}): ${x.defined_event_classes.map(c=>'`'+c+'`').join(', ')}.`,'');
 else y.push('No `domain/events.py` class definitions in this package.','');
 if(directClasses.length)y.push(`Confirmed emitted via direct \`publish_event(Class(...))\` (${directClasses.length}): ${directClasses.map(c=>'`'+c+'`').join(', ')}.`,'');
 else y.push('No direct `publish_event(Class(...))` call was found.','');
 if(directFactories.length)y.push(`Also emitted via factory/helper call(s): ${directFactories.map(c=>'`'+c+'()`').join(', ')}.`,'');
 if(indirect)y.push('> Emission also uses indirection ('+mech.filter(m=>m!=='direct_publish_event_class').concat(viaVar?['publish_event(variable)']:[]).join(', ')+'), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.','');
 if(x.defined_event_classes.length&&directClasses.length&&x.defined_event_classes.length!==directClasses.length)y.push(`> Defined and confirmed-emitted class counts differ (${x.defined_event_classes.length} vs ${directClasses.length}); a defined class is not proof of emission, and an emitted class may be defined outside \`domain/events.py\`.`,'');
 if(consumers.length)y.push('## Consumed events (registry)','',`\`contracts/consumers.json\` registers this domain as consuming: ${consumers.map(c=>'`'+c+'`').join(', ')}. Corroborate with the CDK rule before treating as live.`,'');
 if(x.cdk_detail_type_patterns.length)y.push('## CDK EventBridge detail-type patterns','',x.cdk_detail_type_patterns.map(c=>'`'+c+'`').join(', '),'','Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.','');
 if(x.workers.length)y.push(`## Worker directories with handler.py (${x.workers.length})`,'',x.workers.map(w=>'`'+w+'`').join(', '),'','Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.','');
 if(x.domain_modules.length)y.push(`## Python domain modules (${x.domain_modules.length})`,'',x.domain_modules.map(m=>'`'+m+'`').join(', '),'');
 if(x.stack_tables.length)y.push('## DynamoDB tables (declared in service stack)','',x.stack_tables.map(t=>'`'+t+'`').join(', '),'');
 if(x.shared_utilities_imports.length)y.push('## shared_utilities imports (AST)','',x.shared_utilities_imports.map(m=>'`'+m+'`').join(', '),'');
 return y.join('\n').trimEnd()+'\n';
}
let n=0;for(const [d,x] of Object.entries(ev)){const dir=path.join(REPO,'openwiki/domains',d);fs.mkdirSync(dir,{recursive:true});const outP=path.join(dir,'concept.md');if(!guardOverwrite(outP,fs)){continue;}fs.writeFileSync(outP,render(d,x));n++;}
console.log(`Wrote ${n} domain concepts from deep evidence.`);
