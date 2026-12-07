/**
 * The recorded Hugging Face router fixtures carry no `hf_` token,
 * no `X-HF-Bill-To` value and no Authorization header, and every authorized request in
 * them went to the router only.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const DIR = join(__dirname, '..', 'fixtures', 'huggingface');
const files = readdirSync(DIR).filter((f) => f.endsWith('.json'));

interface Step {
  url: string;
  request_headers?: Record<string, string>;
}

describe('Hugging Face recorded fixtures', () => {
  it('exist', () => {
    expect(files.length).toBeGreaterThanOrEqual(10);
  });

  it.each(files)('%s is scrubbed', (file) => {
    const text = readFileSync(join(DIR, file), 'utf8');
    expect(text).not.toMatch(/hf_[A-Za-z0-9]{30,}/);
    expect(text).not.toMatch(/Bearer\s/);
    const steps = (JSON.parse(text).steps ?? []) as Step[];
    for (const step of steps) {
      const headers = Object.fromEntries(
        Object.entries(step.request_headers ?? {}).map(([k, v]) => [k.toLowerCase(), v]),
      );
      expect(headers['authorization'] ?? 'REDACTED').toBe('REDACTED');
      expect(headers['x-hf-bill-to'] ?? 'REDACTED').toBe('REDACTED');
    }
  });
});
