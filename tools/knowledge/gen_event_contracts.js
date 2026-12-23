#!/usr/bin/env node
/** Generate evidence-only OKF event contract docs from enforceable JSON Schema keywords. */
import fs from 'fs';import path from 'path';import {fileURLToPath} from 'url';
const REPO=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..'),DIR=path.join(REPO,'contracts/events'),OUT=path.join(REPO,'openwiki/contracts'),TODAY='2026-09-02';
const reg=JSON.parse(fs.readFileSync(path.join(REPO,'contracts/consumers.json'),'utf8')),byEvent={};
for(const c of reg.consumers)for(const e of ((c.consumes||{}).events||[]))(byEvent[e]||=[]).push(c.id);
const q=JSON.stringify;let count=0;
for(const file of fs.readdirSync(DIR).filter(f=>f.endsWith('.schema.json')&&f!=='common.defs.schema.json').sort()){
 const id=file.replace('.schema.json',''),s=JSON.parse(fs.readFileSync(path.join(DIR,file))),props=s.properties||{},detail=props.detail||{},dprops=detail.properties||{},cons=byEvent[id]||[];
 const dtype=(props['detail-type']||{}).const||'',source=(props.source||{}).const||'';
 const topReq=s.required||[],detailReq=detail.required||[],optional=Object.keys(dprops).filter(k=>!detailReq.includes(k));
 const y=['---',`id: ${id}`,`title: ${q('Event contract: '+(s.title||dtype||id))}`,'type: Event Contract','status: stable','owners:','  - media-platform','sources:',`  - id: contracts-events-${file.replace(/\./g,'-')}`,`    title: contracts/events/${file}`,`    resource: ../../contracts/events/${file}`,'resource_refs: []'];
 if(cons.length)y.push('relationships:','  - type: relates_to','    target: contracts/consumers.json','    evidence: extracted',`    note: ${q('Registry entries: '+cons.join(', '))}`);else y.push('relationships: []');
 y.push(`generated:
  by: kiro/gpt-5.6-sol
  at: '${TODAY}T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '${TODAY}T00:00:00+00:00'`,'provenance:','  extracted:',`    - ${q(`JSON Schema draft: ${s.$schema||'unspecified'}; schema id: ${s.$id||'unspecified'}.`)}`,`    - ${q(`Enforced constants: detail-type=${dtype||'none'}, source=${source||'none'}.`)}`,`    - ${q(`Required detail fields (${detailReq.length}): ${detailReq.join(', ')||'none'}.`)}`);
 if(cons.length)y.push(`    - ${q(`Registry entries in contracts/consumers.json: ${cons.join(', ')}.`)}`);
 y.push('  inferred: []','update_history:',`  - date: ${TODAY}`,'    change: "Independent truth review: regenerated from enforceable schema keywords; removed prose-description and bus-delivery assumptions."','    by: "review-agent"','---','',`# Event contract: \`${id}\``,'',`- **Schema:** \`contracts/events/${file}\`` ,`- **JSON Schema dialect:** \`${s.$schema||'unspecified'}\`` ,`- **Schema ID:** \`${s.$id||'unspecified'}\`` ,`- **detail-type const:** \`${dtype||'not constrained'}\`` ,`- **source const:** \`${source||'not constrained'}\`` ,`- **Required envelope fields:** ${topReq.map(x=>'`'+x+'`').join(', ')||'none'}` ,`- **Required detail fields (${detailReq.length}):** ${detailReq.map(x=>'`'+x+'`').join(', ')||'none'}` ,`- **Optional declared detail fields (${optional.length}):** ${optional.map(x=>'`'+x+'`').join(', ')||'none'}` ,'',`The schema ${s.additionalProperties===false?'forbids':'does not explicitly forbid'} unknown envelope fields. The detail schema ${detail.additionalProperties===false?'forbids':'does not explicitly forbid'} unknown detail fields.`,'');
 if(cons.length)y.push('## Registry entries','',cons.map(x=>'`'+x+'`').join(', '),'','These are declarations in `contracts/consumers.json`; this document does not infer runtime deployment from the registry alone.','');else y.push('## Registry entries','','None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.','');
 fs.writeFileSync(path.join(OUT,id+'.md'),y.join('\n').trimEnd()+'\n');count++;
}
console.log(`Wrote ${count} evidence-only event contract concepts.`);
