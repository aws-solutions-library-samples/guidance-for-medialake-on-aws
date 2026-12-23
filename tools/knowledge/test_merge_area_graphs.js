#!/usr/bin/env node
import assert from 'assert';import fs from 'fs';import os from 'os';import path from 'path';import cp from 'child_process';import {fileURLToPath} from 'url';
const __dirname=path.dirname(fileURLToPath(import.meta.url));
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'graph-merge-test-'));
try{
 const a={nodes:[
  {id:'api_handler',source_file:'src/assets/api/handler.py',label:'assets handler'},
  {id:'api_handler',source_file:'src/agents/api/handler.py',label:'agents handler'},
  {id:'routes_cost',source_file:'src/agents/api/routes/cost.py',label:'cost'},
  {id:'domain_events',source_file:'src/assets/domain/events.py',label:'asset events'},
  {id:'domain_events',source_file:'src/agents/domain/events.py',label:'agent events'}],edges:[
  {source:'routes_cost',target:'shared_utilities_events',relation:'imports_from',source_file:'src/agents/api/routes/cost.py'},
  {source:'routes_cost',target:'domain_events',relation:'imports_from',source_file:'src/agents/api/routes/cost.py'}]};
 const b={nodes:[{id:'shared_utilities_events',source_file:'shared-utilities/python/shared_utilities/events.py',label:'events.py'}],edges:[]};
 fs.writeFileSync(path.join(tmp,'backend.json'),JSON.stringify(a));fs.writeFileSync(path.join(tmp,'layers.json'),JSON.stringify(b));
 const out=path.join(tmp,'out.json');
 cp.execFileSync('node',[path.join(__dirname,'merge_area_graphs.js'),path.join(tmp,'backend.json'),path.join(tmp,'layers.json'),'--out',out]);
 const g=JSON.parse(fs.readFileSync(out));
 assert.equal(g.nodes.filter(n=>n.original_id==='api_handler').length,2,'duplicate short IDs must survive');
 const shared=g.links.find(e=>e.original_target==='shared_utilities_events');
 assert.equal(shared.target_resolution,'global_unique');
 assert.equal(g.nodes.find(n=>n.id===shared.target).area,'layers');
 const local=g.links.find(e=>e.original_target==='domain_events');
 // same namespace disambiguates agents/domain/events without collapsing assets/domain/events.
 assert.equal(local.target_resolution,'same_namespace');
 assert.match(g.nodes.find(n=>n.id===local.target).source_file,/src\/agents\/domain\/events\.py/);
 console.log('merge_area_graphs regression test passed');
} finally {fs.rmSync(tmp,{recursive:true,force:true});}
