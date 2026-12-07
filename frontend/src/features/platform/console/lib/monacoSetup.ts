/**
 * Monaco editor setup for the service console.
 *
 * Configures `@monaco-editor/react` to use the locally bundled `monaco-editor`
 * package and Vite-built web workers instead of fetching from a CDN — required
 * for strict Content-Security-Policy environments behind CloudFront.
 *
 * Importing this module (for its side effects) once before rendering any
 * `<Editor>` is sufficient. It also registers a lightweight openCypher language
 * for the Neptune console.
 */

import { loader } from '@monaco-editor/react';
import * as monaco from 'monaco-editor';
import editorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker';
import jsonWorker from 'monaco-editor/esm/vs/language/json/json.worker?worker';

declare global {
  interface Window {
    MonacoEnvironment?: monaco.Environment;
  }
}

window.MonacoEnvironment = {
  getWorker(_workerId: string, label: string): Worker {
    if (label === 'json') {
      return new jsonWorker();
    }
    return new editorWorker();
  },
};

loader.config({ monaco });

// openCypher language (lightweight Monarch tokenizer)

const CYPHER_LANGUAGE_ID = 'cypher';

if (!monaco.languages.getLanguages().some((language) => language.id === CYPHER_LANGUAGE_ID)) {
  monaco.languages.register({ id: CYPHER_LANGUAGE_ID });
  monaco.languages.setMonarchTokensProvider(CYPHER_LANGUAGE_ID, {
    ignoreCase: true,
    keywords: [
      'MATCH',
      'OPTIONAL',
      'WHERE',
      'RETURN',
      'WITH',
      'CREATE',
      'MERGE',
      'DELETE',
      'DETACH',
      'SET',
      'REMOVE',
      'ORDER',
      'BY',
      'SKIP',
      'LIMIT',
      'AS',
      'AND',
      'OR',
      'XOR',
      'NOT',
      'IN',
      'STARTS',
      'ENDS',
      'CONTAINS',
      'IS',
      'NULL',
      'TRUE',
      'FALSE',
      'CASE',
      'WHEN',
      'THEN',
      'ELSE',
      'END',
      'UNWIND',
      'CALL',
      'YIELD',
      'DISTINCT',
      'UNION',
      'ON',
      'ASC',
      'DESC',
      'COUNT',
      'EXISTS',
    ],
    tokenizer: {
      root: [
        [/\/\/.*$/, 'comment'],
        [/\/\*/, 'comment', '@comment'],
        [/'(?:[^'\\]|\\.)*'/, 'string'],
        [/"(?:[^"\\]|\\.)*"/, 'string'],
        [/`(?:[^`\\]|\\.)*`/, 'identifier'],
        [/\$[A-Za-z_]\w*/, 'variable'],
        [/:[A-Za-z_]\w*/, 'type'],
        [/\b\d+(?:\.\d+)?\b/, 'number'],
        [/[A-Za-z_]\w*/, { cases: { '@keywords': 'keyword', '@default': 'identifier' } }],
        [/[{}()[\]]/, '@brackets'],
        [/[<>=~|+\-*/%]+/, 'operator'],
      ],
      comment: [
        [/[^/*]+/, 'comment'],
        [/\*\//, 'comment', '@pop'],
        [/[/*]/, 'comment'],
      ],
    },
  });
}

export {};
