/**
 * The prompt template language as the editor sees it: tokenising for
 * highlighting, the names a body references (so an undeclared one can be offered
 * as a variable), and the snippets the Insert menu and `{{` autocomplete add — so a
 * pipeline builder never has to type the syntax.
 *
 */

import type { VariableType } from '../types';

export type TokenKind =
  'text' | 'variable' | 'media' | 'role' | 'block' | 'cache' | 'output' | 'bad';

export interface TemplateToken {
  kind: TokenKind;
  text: string;
  /** For `variable` / `media`: the referenced name (root of the dotted path). */
  name?: string;
}

const TAG_RE = /\{\{[^{}]*\}\}|\{\{\{[^{}]*\}\}\}/g;
const ROLE_RE = /^\{\{\s*role\s+"(system|user|assistant|tool)"\s*\}\}$/;
const MEDIA_RE = /^\{\{\s*(media|voice|character|style)\s+([a-zA-Z_][\w.]*)\s*\}\}$/;
const BLOCK_RE = /^\{\{\s*([#/])(if|unless|each|with)\b([^}]*)\}\}$|^\{\{\s*else\s*\}\}$/;
const CACHE_RE = /^\{\{\s*cache\s*\}\}$/;
const OUTPUT_RE = /^\{\{\s*outputSchema\s*\}\}$/;
const VARIABLE_RE = /^\{\{\{?\s*(?!this\b|@)([a-zA-Z_][\w.]*)\s*\}?\}\}$/;
const THIS_RE = /^\{\{\{?\s*(this|@index)(\.[\w.]*)?\s*\}?\}\}$/;

/** Split a body into highlightable tokens; plain text between tags is `text`. */
export function tokenize(body: string): TemplateToken[] {
  const tokens: TemplateToken[] = [];
  let last = 0;
  for (const match of body.matchAll(TAG_RE)) {
    const start = match.index ?? 0;
    if (start > last) tokens.push({ kind: 'text', text: body.slice(last, start) });
    const tag = match[0];
    tokens.push(classify(tag));
    last = start + tag.length;
  }
  if (last < body.length) tokens.push({ kind: 'text', text: body.slice(last) });
  return tokens;
}

function classify(tag: string): TemplateToken {
  if (ROLE_RE.test(tag)) return { kind: 'role', text: tag };
  if (CACHE_RE.test(tag)) return { kind: 'cache', text: tag };
  if (OUTPUT_RE.test(tag)) return { kind: 'output', text: tag };
  const media = MEDIA_RE.exec(tag);
  if (media) return { kind: 'media', text: tag, name: media[2].split('.')[0] };
  if (BLOCK_RE.test(tag)) {
    const each = /^\{\{\s*#(?:each|with|if|unless)\s+([a-zA-Z_][\w.]*)/.exec(tag);
    return { kind: 'block', text: tag, name: each?.[1]?.split('.')[0] };
  }
  if (THIS_RE.test(tag)) return { kind: 'variable', text: tag };
  const variable = VARIABLE_RE.exec(tag);
  if (variable) return { kind: 'variable', text: tag, name: variable[1].split('.')[0] };
  return { kind: 'bad', text: tag };
}

/** Every root variable name the body references, in first-use order. */
export function referencedNames(body: string): string[] {
  const seen = new Set<string>();
  for (const token of tokenize(body)) {
    if (token.name && token.name !== 'this') seen.add(token.name);
  }
  return [...seen];
}

/** What the autocomplete offers after `{{`. */
export interface Completion {
  label: string;
  insert: string;
  /** Where the caret lands after insertion, relative to `insert` (defaults to its end). */
  caret?: number;
  kind: 'variable' | 'construct';
}

export const CONSTRUCTS: Completion[] = [
  { label: 'role "system"', insert: '{{role "system"}}\n', kind: 'construct' },
  { label: 'role "user"', insert: '{{role "user"}}\n', kind: 'construct' },
  { label: 'role "assistant"', insert: '{{role "assistant"}}\n', kind: 'construct' },
  { label: '#if … /if', insert: '{{#if name}}\n\n{{/if}}', caret: 6, kind: 'construct' },
  {
    label: '#each … /each',
    insert: '{{#each items}}\n{{this}}\n{{/each}}',
    caret: 8,
    kind: 'construct',
  },
  { label: 'outputSchema', insert: '{{outputSchema}}', kind: 'construct' },
  { label: 'cache', insert: '{{cache}}\n', kind: 'construct' },
];

/** The tag that places a variable of this type in the body. */
export function referenceFor(name: string, type: VariableType): string {
  if (type === 'image' || type === 'video' || type === 'audio' || type === 'file')
    return `{{media ${name}}}`;
  if (type === 'voice' || type === 'character' || type === 'style') return `{{${type} ${name}}}`;
  if (type === 'list') return `{{#each ${name}}}\n{{this}}\n{{/each}}`;
  return `{{${name}}}`;
}

export function completionsFor(
  variables: { name: string; type: VariableType }[],
  prefix: string
): Completion[] {
  const lowered = prefix.toLowerCase();
  const fromVariables: Completion[] = variables.map((v) => ({
    label: v.name,
    insert: referenceFor(v.name, v.type),
    kind: 'variable' as const,
  }));
  return [...fromVariables, ...CONSTRUCTS].filter((c) => c.label.toLowerCase().startsWith(lowered));
}
