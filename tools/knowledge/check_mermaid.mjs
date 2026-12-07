#!/usr/bin/env node
// Parse every Mermaid diagram in openwiki/ with Mermaid's own parser.
//
//   node tools/knowledge/check_mermaid.mjs            # every Markdown file under openwiki/
//   node tools/knowledge/check_mermaid.mjs a.md b.md  # only these files
//
// Exit 0 when every diagram parses, 1 when one does not, 2 when the parser is not installed
// (run `npm ci` in tools/knowledge). A diagram that does not parse renders as an error box on
// GitHub and GitLab, so the documentation standard (openwiki/SCHEMA.md) requires this check.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '../..');
const OKF = join(REPO, 'openwiki');

/** Every Markdown file under `dir`, sorted. */
function markdownFiles(dir) {
  const out = [];
  for (const name of readdirSync(dir).sort()) {
    if (name === 'node_modules' || name.startsWith('.')) continue;
    const path = join(dir, name);
    if (statSync(path).isDirectory()) out.push(...markdownFiles(path));
    else if (name.endsWith('.md')) out.push(path);
  }
  return out;
}

/** The body and starting line of every ```mermaid fence in `text`. */
export function mermaidFences(text) {
  const lines = text.split('\n');
  const fences = [];
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].trim() !== '```mermaid') continue;
    const start = i + 1;
    let end = start;
    while (end < lines.length && lines[end].trim() !== '```') end++;
    fences.push({ line: start, body: lines.slice(start, end).join('\n') });
    i = end;
  }
  return fences;
}

async function loadMermaid() {
  let JSDOM;
  try {
    ({ JSDOM } = await import('jsdom'));
  } catch {
    return null;
  }
  const dom = new JSDOM('<!doctype html><html><body></body></html>', { pretendToBeVisual: true });
  const globals = ['window', 'document', 'navigator', 'DOMParser', 'Element', 'HTMLElement', 'SVGElement'];
  for (const key of globals) {
    if (!(key in globalThis)) globalThis[key] = key === 'window' ? dom.window : dom.window[key];
  }
  try {
    const { default: mermaid } = await import('mermaid');
    mermaid.initialize({ startOnLoad: false });
    return mermaid;
  } catch {
    return null;
  }
}

async function main(argv) {
  const mermaid = await loadMermaid();
  if (!mermaid) {
    console.error('mermaid is not installed: run `npm ci` in tools/knowledge');
    return 2;
  }
  const files = argv.length ? argv.map((f) => resolve(f)) : markdownFiles(OKF);
  let diagrams = 0;
  const errors = [];
  for (const file of files) {
    for (const fence of mermaidFences(readFileSync(file, 'utf8'))) {
      diagrams++;
      try {
        await mermaid.parse(fence.body);
      } catch (error) {
        const message = String(error?.message || error).split('\n')[0];
        errors.push(`${relative(REPO, file)}:${fence.line}: ${message}`);
      }
    }
  }
  for (const error of errors) console.log(`ERROR: ${error}`);
  if (errors.length) {
    console.log(`Mermaid check FAILED: ${errors.length} of ${diagrams} diagram(s) do not parse.`);
    return 1;
  }
  console.log(`Mermaid check passed: ${diagrams} diagram(s) parse.`);
  return 0;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).then((code) => process.exit(code));
}
