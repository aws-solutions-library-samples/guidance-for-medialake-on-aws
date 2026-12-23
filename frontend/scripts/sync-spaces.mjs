#!/usr/bin/env node
/**
 * Sync step: copy the highest version of each Space from `extensions/spaces/<id>/<version>/`
 * into the generated, git-ignored folder `frontend/src/spaces/<id>/`.
 *
 * - Replaces the generated folder wholesale (a Space removed from `extensions/` disappears).
 * - Validates every manifest against `extensions/spaces/space-manifest.schema.json`, which is
 *   generated from the `SpaceManifest` model (`make gen-schemas`). The model is the one source
 *   of truth; this script holds no copy of the manifest shape. A bad manifest fails the whole
 *   sync and nothing is written.
 * - Drops a customer Space whose id is in `extensions/spaces/first-party.yaml`, with a warning.
 *   Customer roots are extra source folders (`--customer-root <dir>`, repeatable, or the
 *   path-delimited env `MEDIALAKE_CUSTOMER_SPACES_DIRS`); the delivery path that fills them is
 *   built after phase 1.
 * - Checks the strings of a first-party Space: when it has a `locales/` folder, `en.json` and
 *   `fr.json` must both exist, be valid JSON and hold the same keys. A customer Space needs
 *   neither (English is its fallback). The check below uses Node built-ins only.
 * - Accepts only known file kinds from a customer Space (any id not in `first-party.yaml`):
 *   the script kinds the lint rule covers, plus JSON, CSS and images. Any other file (no
 *   extension, `.vue`, `.md`, a dotfile, a trailing dot), a `package.json`, a `tsconfig*.json`
 *   or `postcss.config.*` anywhere in the folder, and CSS that loads a script (`@plugin`,
 *   `@config`) fails the sync with the file named. It never skips. First-party Spaces are not
 *   checked: they are reviewed code.
 * - Skips Spaces whose manifest says `example: true` with `--exclude-examples` or
 *   `MEDIALAKE_SPACES_EXCLUDE_EXAMPLES=1` (the deploy configuration decides).
 * - Leaves the copy alone and exits 0 when `extensions/` is missing: the UI build receives only
 *   the `frontend/` folder, and the copy made at synth time travels inside it.
 * - Repeatable: the same input gives the same bytes. Files are copied in sorted order and
 *   nothing time-dependent is written.
 *
 * No dependencies: it runs under bare `node` (no `pnpm install`), because CDK synth runs it.
 */
import {
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmdirSync,
  rmSync,
  statSync,
} from 'node:fs';
import { delimiter, dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const SEMVER_DIR = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;

// ---------------------------------------------------------------------------
// JSON Schema check, for the subset pydantic emits. An unknown keyword is an error
// (fail closed), so a schema that grows a feature this check cannot enforce cannot
// pass silently.
// ---------------------------------------------------------------------------
export const SUPPORTED_KEYWORDS = new Set([
  '$defs',
  '$ref',
  'additionalProperties',
  'default',
  'description',
  'enum',
  'items',
  'maxItems',
  'maxLength',
  'minLength',
  'pattern',
  'properties',
  'required',
  'title',
  'type',
]);

function typeOf(value) {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

export function validateSchema(value, schema, root = schema, path = '$') {
  const errors = [];
  for (const key of Object.keys(schema)) {
    if (!SUPPORTED_KEYWORDS.has(key)) {
      throw new Error(
        `space-manifest.schema.json uses keyword "${key}" that the sync step cannot check`
      );
    }
  }
  if (schema.$ref) {
    const name = schema.$ref.replace('#/$defs/', '');
    const target = root.$defs?.[name];
    if (!target) throw new Error(`unresolved $ref ${schema.$ref}`);
    return validateSchema(value, target, root, path);
  }
  const t = typeOf(value);
  if (schema.type === 'integer' ? !Number.isInteger(value) : schema.type && schema.type !== t) {
    return [`${path}: expected ${schema.type}, got ${t}`];
  }
  if (schema.enum && !schema.enum.includes(value)) {
    errors.push(`${path}: ${JSON.stringify(value)} is not one of ${schema.enum.join(', ')}`);
  }
  if (t === 'string') {
    if (schema.minLength !== undefined && value.length < schema.minLength) {
      errors.push(`${path}: shorter than ${schema.minLength}`);
    }
    if (schema.maxLength !== undefined && value.length > schema.maxLength) {
      errors.push(`${path}: longer than ${schema.maxLength}`);
    }
    if (schema.pattern !== undefined && !new RegExp(schema.pattern).test(value)) {
      errors.push(`${path}: ${JSON.stringify(value)} does not match ${schema.pattern}`);
    }
  }
  if (t === 'array') {
    if (schema.maxItems !== undefined && value.length > schema.maxItems) {
      errors.push(`${path}: more than ${schema.maxItems} items`);
    }
    if (schema.items) {
      value.forEach((item, i) =>
        errors.push(...validateSchema(item, schema.items, root, `${path}[${i}]`))
      );
    }
  }
  if (t === 'object') {
    const props = schema.properties ?? {};
    for (const key of schema.required ?? []) {
      if (!(key in value)) errors.push(`${path}: missing "${key}"`);
    }
    for (const [key, v] of Object.entries(value)) {
      if (key in props) errors.push(...validateSchema(v, props[key], root, `${path}.${key}`));
      else if (schema.additionalProperties === false) errors.push(`${path}: unknown key "${key}"`);
    }
  }
  return errors;
}

// ---------------------------------------------------------------------------

export function readFirstParty(file) {
  if (!existsSync(file))
    return { ids: new Set(), warning: `${file} is missing; no first-party ids` };
  const ids = new Set();
  let inList = false;
  let seenKey = false;
  let itemIndent = null;
  const lines = readFileSync(file, 'utf8').split('\n');
  for (const [i, raw] of lines.entries()) {
    const at = `${file}:${i + 1}`;
    const line = raw.replace(/#.*$/, '').trimEnd();
    // The reader is deliberately small. It refuses what it cannot read exactly, so a file it
    // misreads cannot add an id: a second YAML document, a repeated key, an item nested under
    // an item. A refusal is an error (the build stops), not an empty list.
    if (/^(---|\.\.\.)(\s|$)/.test(line))
      throw new Error(`${at}: a document marker; first-party.yaml holds one document`);
    if (/^first_party:\s*$/.test(line)) {
      if (seenKey) throw new Error(`${at}: "first_party:" appears twice`);
      seenKey = true;
      inList = true;
    } else if (/^\S/.test(line)) {
      inList = false; // another top-level key ends the list
    } else if (inList && line.trim() !== '') {
      const m = /^(\s+)-\s*([A-Za-z0-9-]+)\s*$/.exec(line);
      if (m) {
        itemIndent ??= m[1];
        if (m[1] !== itemIndent)
          throw new Error(`${at}: list items must share one indent; this one is nested or shifted`);
        ids.add(m[2]);
      } else if (/^\s+-/.test(line)) {
        throw new Error(`${at}: a list item that is not a plain id`);
      }
    }
  }
  return { ids, warning: null };
}

/**
 * File kinds a customer Space may hold. One list for the sync step and the lint config.
 *
 * - Script kinds: the bundler runs them as code, so each is linted by the customer rule
 *   (`eslint.config.js` builds its `files` patterns from this list, in every letter case).
 * - Non-code kinds: the bundler reads them as data, a stylesheet or an asset URL and never
 *   runs them as script. Markdown is not here: the bundler treats an unknown extension such as
 *   `.md` as script, and it treats `.JSON` or `.CSS` the same way, so these are matched in
 *   lower case only. A test asks the bundler for each kind and ties the two lists together.
 */
export const SCRIPT_EXTENSIONS = ['js', 'jsx', 'mjs', 'cjs', 'ts', 'tsx', 'mts', 'cts'];
export const NON_CODE_EXTENSIONS = [
  'json',
  'css',
  'png',
  'jpg',
  'jpeg',
  'gif',
  'webp',
  'avif',
  'svg',
  'ico',
];

/** Names the build tools read as configuration, wherever they sit in a Space folder. */
const TOOL_CONFIG_NAME = /^(package\.json|[jt]sconfig(\..*)?\.json|postcss\.config\..*)$/i;
/** CSS directives that load a script at build time (Tailwind). */
const CSS_LOADS_SCRIPT = /@(plugin|config)\b/i;

/** CSS escapes decoded (`\\70lugin` is `plugin`), so a directive cannot hide behind one. */
/**
 * Comments removed. Tailwind drops them before it reads an at-rule name, so `@plu/**\/gin` is
 * `@plugin`. Removed before and after the escapes are decoded.
 */
const cssWithoutComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '');

const cssUnescape = (text) =>
  text.replace(/\\([0-9a-fA-F]{1,6})\s?|\\([\s\S])/g, (_m, hex, ch) =>
    hex ? String.fromCodePoint(Math.min(parseInt(hex, 16), 0x10ffff)) : ch
  );

const asciiLower = (text) => text.replace(/[A-Z]/g, (c) => c.toLowerCase());

// ---------------------------------------------------------------------------
// Scan of a customer Space's script files: imports and direct network calls.
//
// A guard against mistakes, not against a hostile author (design, "Where the two
// customer-Space rules are enforced"): it refuses the plain spellings a well-meaning author
// would write. A hidden spelling (`const w = window; w.fetch(x)`, a computed property) is not
// chased; the lint rule `spaces/sdk-only` and the app's security policy are the other layers.
// A comment or a quoted text that holds one of the words is not refused: the scan reads
// tokens, and a comment, a string and a template's text are not code.
// shortcut: a small tokenizer, not a parser. A regular expression after `}` or `)` reads as a
// division, and an apostrophe in JSX text hides the rest of its line. Upgrade to a real parser
// only if a plain mistake gets through.
// ---------------------------------------------------------------------------
const SDK_ENTRY_POINTS = ['ui', 'media', 'data', 'shell', 'agents'];
const ALLOWED_PACKAGES = new Set([
  'react',
  'react/jsx-runtime',
  ...SDK_ENTRY_POINTS.map((name) => `@medialake/spaces-sdk/${name}`),
]);
const NETWORK_WORDS = new Set(['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource']);
const GLOBAL_OBJECTS = new Set(['window', 'globalThis', 'self']);
// After these a `/` starts a regular expression; after any other word, number or `)]}` it divides.
const REGEX_AFTER_WORD = new Set([
  'return',
  'typeof',
  'case',
  'in',
  'of',
  'delete',
  'void',
  'throw',
  'new',
  'else',
  'do',
  'yield',
  'await',
]);
const IDENT_START = /[\p{L}_$]/u;
const IDENT_PART = /[\p{L}\p{N}_$]/u;

/**
 * Tokens of a script, with comments dropped. A string token holds its text; a template without
 * `${}` holds its text too, and the code inside a `${}` is tokenized like any other code.
 * @returns {{t: 'id'|'str'|'tpl'|'num'|'p', v: string, line: number, plain?: boolean}[]}
 */
function tokenize(text) {
  const out = [];
  const braces = []; // one open-brace count per template we are inside the `${}` of
  let line = 1;
  let i = 0;
  const n = text.length;
  const push = (t, v) => out.push({ t, v, line });

  // Read template text from i (just after the opening backtick or the closing `}` of a `${}`).
  const template = () => {
    const startLine = line;
    let body = '';
    while (i < n) {
      const c = text[i];
      if (c === '\\') {
        body += text.slice(i, i + 2);
        if (text[i + 1] === '\n') line += 1;
        i += 2;
      } else if (c === '`') {
        i += 1;
        out.push({ t: 'tpl', v: body, line: startLine, plain: true });
        return;
      } else if (c === '$' && text[i + 1] === '{') {
        i += 2;
        out.push({ t: 'tpl', v: body, line: startLine, plain: false });
        braces.push(0);
        return;
      } else {
        if (c === '\n') line += 1;
        body += c;
        i += 1;
      }
    }
  };

  while (i < n) {
    const c = text[i];
    if (c === '\n') {
      line += 1;
      i += 1;
    } else if (/\s/.test(c)) {
      i += 1;
    } else if (c === '/' && text[i + 1] === '/') {
      while (i < n && text[i] !== '\n') i += 1;
    } else if (c === '/' && text[i + 1] === '*') {
      const end = text.indexOf('*/', i + 2);
      const stop = end === -1 ? n : end + 2;
      for (let k = i; k < stop; k += 1) if (text[k] === '\n') line += 1;
      i = stop;
    } else if (c === '"' || c === "'") {
      // A quote ends at the same quote or at the end of the line, so a stray apostrophe (JSX
      // text) costs at most the rest of its own line.
      let body = '';
      i += 1;
      while (i < n && text[i] !== c && text[i] !== '\n') {
        if (text[i] === '\\' && text[i + 1] !== undefined && text[i + 1] !== '\n') {
          body += text[i] + text[i + 1];
          i += 2;
        } else {
          body += text[i];
          i += 1;
        }
      }
      if (text[i] === c) i += 1;
      push('str', body);
    } else if (c === '`') {
      i += 1;
      template();
    } else if (c === '}' && braces.length && braces.at(-1) === 0) {
      braces.pop();
      i += 1;
      template();
    } else if (c === '/') {
      const prev = out.at(-1);
      const divides =
        prev &&
        (prev.t === 'num' ||
          prev.t === 'str' ||
          prev.t === 'tpl' ||
          (prev.t === 'id' && !REGEX_AFTER_WORD.has(prev.v)) ||
          (prev.t === 'p' && [')', ']', '}'].includes(prev.v)));
      if (divides || (prev && prev.t === 'p' && prev.v === '<')) {
        push('p', '/');
        i += 1;
      } else {
        // A regular expression literal: skip to the closing slash, or the end of the line.
        let inClass = false;
        i += 1;
        while (i < n && text[i] !== '\n') {
          if (text[i] === '\\') i += 1;
          else if (text[i] === '[') inClass = true;
          else if (text[i] === ']') inClass = false;
          else if (text[i] === '/' && !inClass) break;
          i += 1;
        }
        if (text[i] === '/') i += 1;
        push('num', 'regex');
      }
    } else if (IDENT_START.test(c)) {
      let k = i + 1;
      while (k < n && IDENT_PART.test(text[k])) k += 1;
      push('id', text.slice(i, k));
      i = k;
    } else if (/[0-9]/.test(c)) {
      let k = i + 1;
      while (k < n && /[\w.]/.test(text[k])) k += 1;
      push('num', text.slice(i, k));
      i = k;
    } else {
      if (braces.length) {
        if (c === '{') braces[braces.length - 1] += 1;
        else if (c === '}') braces[braces.length - 1] -= 1;
      }
      push('p', c);
      i += 1;
    }
  }
  return out;
}

// A word that only names a member, prop, parameter, method or class field is not a call.
const MEMBER_MODIFIERS = new Set([
  'async',
  'static',
  'public',
  'private',
  'protected',
  'readonly',
  'get',
  'set',
  'declare',
  'abstract',
  'override',
  'export',
  'default',
  'function',
]);
// Before a type annotation or `new`: the three constructors are used, not named.
const CTOR_USE_AFTER = new Set(['new', 'instanceof', 'typeof', ':', '|', '&']);

/** Is the word at tokens[i] a use of the network API, not just a name? */
function isNetworkUse(tokens, i, qualified) {
  const word = tokens[i].v;
  const prev = tokens[i - 1];
  const next = tokens[i + 1];
  if (qualified) return true; // window.fetch, globalThis.WebSocket, ...
  const prevIs = (v) => prev && (prev.t === 'p' || prev.t === 'id') && prev.v === v;
  if (word !== 'fetch') return CTOR_USE_AFTER.has(prev?.v) && prev.t !== 'str';
  if (prevIs('=') || prevIs('return')) return !(next && next.v === '=');
  if (!(next && next.t === 'p' && next.v === '(')) return false;
  // `fetch(...)`: a call, unless it is followed by a body or a return type, which makes it
  // a method or function being defined (`{ fetch() {} }`, `fetch(): void`).
  let depth = 0;
  let k = i + 1;
  for (; k < tokens.length; k += 1) {
    if (tokens[k].t !== 'p') continue;
    if (tokens[k].v === '(') depth += 1;
    else if (tokens[k].v === ')' && (depth -= 1) === 0) break;
  }
  const after = tokens[k + 1];
  if (!after || after.t !== 'p') return true;
  if (after.v === '{') return false;
  const definedAfter =
    !prev || ['{', ';', ',', '}'].includes(prev.v) || MEMBER_MODIFIERS.has(prev.v);
  return !(after.v === ':' && definedAfter);
}

/** Is `specifier`, imported from `file` (relative to the Space folder), an allowed target? */
function importAllowed(specifier, file) {
  if (ALLOWED_PACKAGES.has(specifier)) return true;
  if (!specifier.startsWith('./') && !specifier.startsWith('../')) return false;
  const target = posix.normalize(posix.join(posix.dirname(file), specifier));
  return target !== '..' && !target.startsWith('../');
}

/**
 * What is wrong with one script file of a customer Space: an import, `require(` or `import()`
 * of a target that is not allowed, and a direct network call. One line per problem, each
 * `<file>:<line>: <what>; <what to use instead>`; empty when the file is accepted.
 * @param {string} file path relative to the Space folder, `/` separated
 * @param {string} text the file's source
 * @returns {string[]}
 */
export function scriptProblems(file, text) {
  const tokens = tokenize(text);
  const problems = [];
  const IMPORT_HINT =
    "use '@medialake/spaces-sdk/{ui,media,data,shell,agents}', 'react' or a file inside the Space's own folder";
  const NETWORK_HINT =
    "reach the API through the client in '@medialake/spaces-sdk/data' (a customer Space makes no network call of its own)";
  const specifier = (tok, line) => {
    if (!importAllowed(tok.v, file)) {
      problems.push(`${file}:${line}: import of '${tok.v}' is not allowed; ${IMPORT_HINT}`);
    }
  };
  const computed = (line, how) =>
    problems.push(`${file}:${line}: ${how} loads a module by a computed name; ${IMPORT_HINT}`);
  // A string, or a template with no `${}`, is a name written out.
  const literal = (tok) =>
    tok && (tok.t === 'str' || (tok.t === 'tpl' && tok.plain)) ? tok : null;

  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (tok.t !== 'id') continue;
    const prev = tokens[i - 1];
    const next = tokens[i + 1];
    const afterDot = prev && prev.t === 'p' && prev.v === '.';
    const owner = afterDot ? tokens[i - 2] : null;
    const global = afterDot && owner && owner.t === 'id' && GLOBAL_OBJECTS.has(owner.v);

    if (tok.v === 'import' && !afterDot) {
      if (next && next.t === 'p' && next.v === '(') {
        const arg = literal(tokens[i + 2]);
        if (arg) specifier(arg, tok.line);
        else computed(tok.line, 'import()');
      } else if (literal(next)) {
        specifier(next, tok.line); // a bare import statement
      }
    } else if (tok.v === 'from' && !afterDot && literal(next)) {
      specifier(next, tok.line); // an import or re-export with a from clause
    } else if (tok.v === 'require' && !afterDot && next && next.t === 'p' && next.v === '(') {
      const arg = literal(tokens[i + 2]);
      if (arg) specifier(arg, tok.line);
      else computed(tok.line, 'require()');
    } else if (
      NETWORK_WORDS.has(tok.v) &&
      (!afterDot || global) &&
      isNetworkUse(tokens, i, global)
    ) {
      problems.push(`${file}:${tok.line}: ${tok.v} is a direct network call; ${NETWORK_HINT}`);
    } else if (
      tok.v === 'sendBeacon' &&
      afterDot &&
      owner &&
      owner.t === 'id' &&
      owner.v === 'navigator'
    ) {
      problems.push(
        `${file}:${tok.line}: navigator.sendBeacon is a direct network call; ${NETWORK_HINT}`
      );
    }
  }
  return problems;
}

/**
 * What is wrong with the files of a customer Space; empty when all are accepted.
 * @param {string[]} files relative paths, `/` separated
 * @param {(file: string) => string} [readText] reads a file, for the CSS content check
 * @returns {string[]} one line per problem, each starting with the file path
 */
export function customerFileProblems(files, readText) {
  const problems = [];
  for (const file of files) {
    const name = file.split('/').at(-1);
    const dot = name.lastIndexOf('.');
    const rawExt = dot > 0 && dot < name.length - 1 ? name.slice(dot + 1) : '';
    // Script kinds are linted in every letter case. A non-code kind counts only as written
    // here, in lower case: the bundler reads `x.JSON` or `x.CSS` as script.
    const isScript = SCRIPT_EXTENSIONS.includes(asciiLower(rawExt));
    const isNonCode = NON_CODE_EXTENSIONS.includes(rawExt);
    const ext = rawExt;
    if (name.startsWith('.')) {
      problems.push(`${file}: a hidden file is not allowed in a customer Space`);
    } else if (TOOL_CONFIG_NAME.test(name)) {
      problems.push(`${file}: build tools read this file; it is not allowed in a customer Space`);
    } else if (!isScript && !isNonCode) {
      problems.push(
        `${file}: ${ext ? `".${ext}"` : 'no extension'} is not an allowed file kind (allowed: ${[...SCRIPT_EXTENSIONS, ...NON_CODE_EXTENSIONS].join(', ')})`
      );
    } else if (isScript && readText) {
      problems.push(...scriptProblems(file, readText(file)));
    } else if (
      isNonCode &&
      ext === 'css' &&
      readText &&
      CSS_LOADS_SCRIPT.test(cssWithoutComments(cssUnescape(cssWithoutComments(readText(file)))))
    ) {
      problems.push(`${file}: a stylesheet may not load a script (@plugin, @config)`);
    }
  }
  return problems;
}

/** Dotted paths of every leaf of a nested object. */
export function flattenKeys(obj, prefix = '') {
  const keys = [];
  for (const key of Object.keys(obj)) {
    const full = prefix ? `${prefix}.${key}` : key;
    const value = obj[key];
    if (typeof value === 'object' && value !== null) keys.push(...flattenKeys(value, full));
    else keys.push(full);
  }
  return keys;
}

/**
 * Problems with the strings of one first-party Space folder (`<dir>/locales/{en,fr}.json`).
 * No `locales/` folder means no strings and no problem.
 * @param {string} dir
 * @returns {string[]}
 */
export function localeProblems(dir) {
  const folder = join(dir, 'locales');
  if (!existsSync(folder)) return [];
  const problems = [];
  const keys = {};
  for (const lang of ['en', 'fr']) {
    const file = join(folder, `${lang}.json`);
    if (!existsSync(file)) {
      problems.push(
        `locales/${lang}.json is missing (a first-party Space ships English and French)`
      );
      continue;
    }
    try {
      const data = JSON.parse(readFileSync(file, 'utf8'));
      if (typeof data !== 'object' || data === null || Array.isArray(data)) {
        problems.push(`locales/${lang}.json: expected an object`);
      } else keys[lang] = new Set(flattenKeys(data));
    } catch (e) {
      problems.push(`locales/${lang}.json: not valid JSON (${e.message})`);
    }
  }
  if (keys.en && keys.fr) {
    for (const k of [...keys.en].sort()) {
      if (!keys.fr.has(k)) problems.push(`locales/fr.json: missing key ${k}`);
    }
    for (const k of [...keys.fr].sort()) {
      if (!keys.en.has(k)) problems.push(`locales/fr.json: key ${k} is not in locales/en.json`);
    }
  }
  return problems;
}

/**
 * The folder that ships for each Space id under a source root: the highest version.
 * @returns {{id: string, version: string, dir: string}[]}
 */
export function spaceSourceDirs(root) {
  if (!existsSync(root) || !statSync(root).isDirectory()) return [];
  const out = [];
  for (const id of subdirs(root)) {
    const versions = subdirs(join(root, id)).filter((v) => SEMVER_DIR.test(v));
    if (versions.length === 0) continue;
    const version = versions.sort(compareSemver).at(-1);
    out.push({ id, version, dir: join(root, id, version) });
  }
  return out;
}

/**
 * Where the sync stages its copy, and parks the old one while swapping.
 *
 * Not under `frontend/src`: the UI source asset and the repo-root assets walk `frontend/`, and
 * a second process that stages at the same moment makes that walk fail with ENOENT. Both
 * asset lists exclude `node_modules` (`automated_ui_deployment.py`, `REPO_EXCLUDES`), and it
 * is on the same filesystem as `src`, so the final rename stays atomic.
 */
export function stageDirs(frontendDir, pid) {
  const base = join(frontendDir, 'node_modules');
  return { stage: join(base, `.spaces-stage-${pid}`), old: join(base, `.spaces-old-${pid}`) };
}

/** Rename a folder; copy and delete when the rename would cross a filesystem. */
export function moveDir(from, to, rename = renameSync) {
  try {
    rename(from, to);
  } catch (e) {
    if (e.code !== 'EXDEV') throw e;
    cpSync(from, to, { recursive: true });
    rmSync(from, { recursive: true, force: true });
  }
}

/**
 * Put `stage` in place of `dest`. The old folder is renamed away first and deleted after, so
 * `src/spaces` is missing for the time of one rename, not for the time of a recursive delete.
 * shortcut: that gap remains (Node has no atomic exchange of two folders); it only exists when
 * the bytes changed. If a concurrent sync won the swap with the same input, ours is dropped.
 */
function swapIn(stage, dest, old) {
  try {
    moveDir(dest, old);
  } catch (e) {
    if (e.code !== 'ENOENT') throw e; // nothing there yet, or another sync moved it
  }
  try {
    moveDir(stage, dest);
  } catch (e) {
    if (e.code !== 'ENOTEMPTY' && e.code !== 'EEXIST') throw e; // another sync got there first
  }
}

function semverKey(name) {
  return SEMVER_DIR.exec(name).slice(1, 4).map(Number);
}

function compareSemver(a, b) {
  const [x, y] = [semverKey(a), semverKey(b)];
  for (let i = 0; i < 3; i += 1) if (x[i] !== y[i]) return x[i] - y[i];
  return 0;
}

function subdirs(dir) {
  return readdirSync(dir, { withFileTypes: true })
    .filter((e) => e.isDirectory())
    .map((e) => e.name)
    .sort();
}

/**
 * Every file under `dir` as sorted relative paths, `release.yaml` and READMEs left out.
 * A symbolic link is never followed or copied (it could point outside the Space); each one is
 * reported through `links`, so the sync can warn instead of shipping a short copy in silence.
 */
function filesUnder(dir, base = dir, out = [], links = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true }).sort((a, b) =>
    a.name < b.name ? -1 : a.name > b.name ? 1 : 0
  )) {
    const full = join(dir, entry.name);
    if (entry.isSymbolicLink()) links.push(full);
    else if (entry.isDirectory()) filesUnder(full, base, out, links);
    else if (
      entry.isFile() &&
      !(dir === base && ['release.yaml', 'README.md'].includes(entry.name))
    ) {
      out.push(full.slice(base.length + 1));
    }
  }
  return out;
}

function sameTree(a, b) {
  const [fa, fb] = [filesUnder(a, a, []), filesUnder(b, b, [])];
  return (
    fa.length === fb.length &&
    fa.every((f, i) => f === fb[i] && readFileSync(join(a, f)).equals(readFileSync(join(b, f))))
  );
}

/**
 * Collect the Spaces of one source root: the highest version of each id.
 * @returns {{spaces: object[], errors: string[]}}
 */
function collectRoot(root, schema, label) {
  const spaces = [];
  const errors = [];
  if (!existsSync(root) || !statSync(root).isDirectory()) return { spaces, errors };
  for (const id of subdirs(root)) {
    const versions = subdirs(join(root, id)).filter((v) => SEMVER_DIR.test(v));
    if (versions.length === 0) continue;
    const version = versions.sort(compareSemver).at(-1);
    const dir = join(root, id, version);
    const manifestPath = join(dir, 'space-manifest.json');
    const where = `${label}/${id}/${version}/space-manifest.json`;
    let manifest;
    try {
      manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
    } catch (e) {
      errors.push(`${where}: ${e.code === 'ENOENT' ? 'missing' : `not valid JSON (${e.message})`}`);
      continue;
    }
    const problems = validateSchema(manifest, schema);
    if (manifest.id !== id)
      problems.push(`$.id: directory is "${id}" but the manifest says "${manifest.id}"`);
    if (manifest.version !== version) {
      problems.push(
        `$.version: directory is "${version}" but the manifest says "${manifest.version}"`
      );
    }
    if (problems.length === 0 && !existsSync(join(dir, manifest.entry))) {
      problems.push(`$.entry: "${manifest.entry}" does not exist`);
    }
    if (problems.length) errors.push(...problems.map((p) => `${where}: ${p}`));
    else spaces.push({ id, version, dir, manifest, label });
  }
  return { spaces, errors };
}

/**
 * @param {object} opts
 * @param {string} opts.repoRoot
 * @param {string} opts.frontendDir
 * @param {boolean} [opts.excludeExamples]
 * @param {string[]} [opts.customerRoots]
 * @returns {{status: 'no-extensions'|'synced', spaces: string[], warnings: string[]}}
 */
export function syncSpaces({ repoRoot, frontendDir, excludeExamples = false, customerRoots = [] }) {
  const extensions = join(repoRoot, 'extensions');
  if (!existsSync(extensions)) {
    return { status: 'no-extensions', spaces: [], warnings: [] };
  }
  const spacesRoot = join(extensions, 'spaces');
  const warnings = [];
  const schemaPath = join(spacesRoot, 'space-manifest.schema.json');
  if (!existsSync(spacesRoot) && customerRoots.length === 0) {
    // No Spaces at all: the generated folder is replaced by nothing.
    rmSync(join(frontendDir, 'src', 'spaces'), { recursive: true, force: true });
    return { status: 'synced', spaces: [], warnings };
  }
  if (!existsSync(schemaPath)) {
    throw new Error(`${schemaPath} is missing; run \`make gen-schemas\``);
  }
  const schema = JSON.parse(readFileSync(schemaPath, 'utf8'));
  const first = readFirstParty(join(spacesRoot, 'first-party.yaml'));
  if (first.warning) warnings.push(first.warning);

  const errors = [];
  const chosen = new Map();
  const own = collectRoot(spacesRoot, schema, 'extensions/spaces');
  errors.push(...own.errors);
  for (const space of own.spaces) {
    chosen.set(space.id, space);
    if (first.ids.has(space.id)) {
      errors.push(
        ...localeProblems(space.dir).map(
          (p) => `extensions/spaces/${space.id}/${space.version}/${p}`
        )
      );
    }
  }
  for (const [i, root] of customerRoots.entries()) {
    const got = collectRoot(resolve(root), schema, `customer[${i}]`);
    errors.push(...got.errors);
    for (const space of got.spaces) {
      if (first.ids.has(space.id) || chosen.has(space.id)) {
        warnings.push(
          `customer Space "${space.id}" dropped: its id belongs to a first-party Space (first-party wins)`
        );
      } else chosen.set(space.id, space);
    }
  }
  // A customer Space is any Space whose id is not on the first-party list. Closed unless
  // allowed: a file of a kind the lint rule does not cover is refused, not skipped.
  for (const space of chosen.values()) {
    if (first.ids.has(space.id)) continue;
    const files = filesUnder(space.dir);
    const where = `${space.label}/${space.id}/${space.version}`;
    errors.push(
      ...customerFileProblems(files, (f) => readFileSync(join(space.dir, f), 'utf8')).map(
        (p) => `${where}/${p}`
      )
    );
  }
  if (errors.length) {
    throw new Error(`Space manifests are invalid; nothing was written:\n  ${errors.join('\n  ')}`);
  }

  const selected = [...chosen.values()]
    .filter((s) => !(excludeExamples && s.manifest.example === true))
    .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));

  // Stage, then swap, so a failed copy never leaves a half-written folder.
  const dest = join(frontendDir, 'src', 'spaces');
  const { stage, old } = stageDirs(frontendDir, process.pid);
  const nodeModules = join(frontendDir, 'node_modules');
  const madeNodeModules = !existsSync(nodeModules);
  rmSync(stage, { recursive: true, force: true });
  rmSync(old, { recursive: true, force: true });
  mkdirSync(stage, { recursive: true });
  try {
    for (const space of selected) {
      const links = [];
      for (const file of filesUnder(space.dir, space.dir, [], links)) {
        const target = join(stage, space.id, file);
        mkdirSync(dirname(target), { recursive: true });
        copyFileSync(join(space.dir, file), target);
      }
      for (const link of links) {
        warnings.push(
          `symbolic link ${link} skipped: Space files are copied, links are not followed`
        );
      }
    }
    if (existsSync(dest) && sameTree(stage, dest)) {
      // Same bytes already in place: leave them untouched so a running dev server or test
      // run does not see the folder disappear and come back.
      rmSync(stage, { recursive: true, force: true });
    } else {
      swapIn(stage, dest, old);
    }
  } finally {
    rmSync(stage, { recursive: true, force: true });
    rmSync(old, { recursive: true, force: true });
    if (madeNodeModules) {
      try {
        rmdirSync(nodeModules); // only if empty: a folder that is not ours stays
      } catch {
        // not empty or already gone
      }
    }
  }
  return { status: 'synced', spaces: selected.map((s) => s.id), warnings };
}

function main(argv) {
  const here = dirname(fileURLToPath(import.meta.url));
  const frontendDir = resolve(here, '..');
  const customerRoots = (process.env.MEDIALAKE_CUSTOMER_SPACES_DIRS ?? '')
    .split(delimiter)
    .filter(Boolean);
  let excludeExamples = process.env.MEDIALAKE_SPACES_EXCLUDE_EXAMPLES === '1';
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--exclude-examples') excludeExamples = true;
    else if (argv[i] === '--customer-root') customerRoots.push(argv[(i += 1)]);
    else throw new Error(`unknown argument ${argv[i]}`);
  }
  const result = syncSpaces({
    repoRoot: resolve(frontendDir, '..'),
    frontendDir,
    excludeExamples,
    customerRoots,
  });
  for (const w of result.warnings) console.warn(`sync-spaces: warning: ${w}`);
  if (result.status === 'no-extensions') {
    console.log('sync-spaces: no extensions/ folder; leaving src/spaces as it is');
  } else {
    console.log(
      `sync-spaces: ${result.spaces.length} Space(s): ${result.spaces.join(', ') || '(none)'}`
    );
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    main(process.argv.slice(2));
  } catch (e) {
    console.error(`sync-spaces: ${e.message}`);
    process.exit(1);
  }
}
