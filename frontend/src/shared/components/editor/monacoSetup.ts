/**
 * Monaco one-time setup for Vite.
 *
 * Bundles the Monaco web workers locally (instead of the default CDN loader)
 * and points `@monaco-editor/react` at the bundled `monaco-editor` instance.
 * Keeps the app self-contained (no external CDN / CSP issues).
 *
 * Moved here from `diff/` when the second consumer arrived: the wiring is generic,
 * so a diff-flavoured home would have invited a copy per feature. `CodeEditor` and
 * `DiffViewer` now share this one.
 *
 * NOTE: this module statically imports the whole `monaco-editor` package, so
 * anything importing it pulls Monaco into its chunk. Import it only from a module
 * that is itself lazily loaded — see `MonacoCodeEditor`.
 *
 * The service console keeps a separate setup (`features/platform/console/lib`)
 * because it also registers a Cypher language and its own workers. Folding the two
 * together is a worthwhile follow-up, not a side effect of this change.
 */

import { loader } from '@monaco-editor/react';
import * as monaco from 'monaco-editor';
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker';
import JsonWorker from 'monaco-editor/esm/vs/language/json/json.worker?worker';

let configured = false;

/** Idempotently wire Monaco workers, loader, and JSON diagnostics. Safe to call on every import. */
export function setupMonaco(): void {
  if (configured) return;
  configured = true;

  (self as unknown as { MonacoEnvironment?: monaco.Environment }).MonacoEnvironment = {
    getWorker(_workerId: string, label: string) {
      if (label === 'json') return new JsonWorker();
      return new EditorWorker();
    },
  };

  // The JSON worker is bundled above — this turns it on. Both consumers of the
  // JSON editor feed a strict-JSON destination (a node's config_schema object, a
  // template variable substituted into a resource body), so comments and trailing
  // commas are errors here exactly as they would be at the destination: the
  // squiggle appears under the character that will fail, instead of the failure
  // surfacing later as a schema violation about a field no longer on screen.
  // Schema fetching stays off — validation never reaches out over the network.
  // (monaco-editor 0.55 moved this off `languages.json` to the top-level `json`
  // namespace; the old path survives only as a `{ deprecated: true }` marker.)
  monaco.json.jsonDefaults.setDiagnosticsOptions({
    validate: true,
    allowComments: false,
    comments: 'error',
    trailingCommas: 'error',
    schemaValidation: 'error',
    enableSchemaRequest: false,
  });

  loader.config({ monaco });
}
