/**
 * Text-document format helpers — the pure logic behind TextDocumentViewer.
 *
 * Separate from the component so the file exporting a component exports ONLY
 * the component (react-refresh), and so the parsing logic is unit-testable
 * without mounting anything.
 */

export type TextKind = 'markdown' | 'json' | 'csv' | 'plain';

/** Classify the proxy format into a rendering mode. */
export function textKindForFormat(format: string): TextKind {
  const f = format.toLowerCase();
  if (f === 'md' || f === 'markdown') return 'markdown';
  if (f === 'json' || f === 'jsonl' || f === 'ndjson') return 'json';
  if (f === 'csv') return 'csv';
  return 'plain';
}

/**
 * Minimal RFC-4180 CSV parse: quoted fields, escaped quotes, embedded
 * newlines. Returns rows of cells; never throws — a malformed tail parses as
 * literal text, which for a *viewer* is the right failure mode.
 */
export function parseCsv(text: string, maxRows: number): { rows: string[][]; truncated: boolean } {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }
    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i++;
      row.push(cell);
      cell = '';
      rows.push(row);
      row = [];
      if (rows.length > maxRows) return { rows: rows.slice(0, maxRows), truncated: true };
    } else {
      cell += ch;
    }
  }
  if (cell !== '' || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return { rows: rows.slice(0, maxRows), truncated: rows.length > maxRows };
}

/** Pretty-print JSON (or JSONL line-by-line); malformed input returns null. */
export function prettyJson(text: string, format: string): string | null {
  try {
    if (format === 'jsonl' || format === 'ndjson') {
      const lines = text.split('\n').filter((line) => line.trim() !== '');
      return lines.map((line) => JSON.stringify(JSON.parse(line), null, 2)).join('\n');
    }
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return null;
  }
}
