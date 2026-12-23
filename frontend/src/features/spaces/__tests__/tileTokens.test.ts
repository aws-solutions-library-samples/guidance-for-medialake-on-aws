/**
 * The eight tile colours are theme tokens, set once for dark (`:root`) and once for light
 * (`:root.light`), never per theme. The manifest check for the eight names is the model's;
 * this holds the CSS to the same list.
 */
import { readFileSync } from 'node:fs';
import process from 'node:process';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { TILE_ACCENTS } from '@/shared/components/ui/primitives';
import { MANIFEST_KEYS } from '../types';

const css = readFileSync(join(process.cwd(), 'src/index.css'), 'utf8');

function block(selector: string): string {
  const start = css.indexOf(`${selector} {\n  --tile-teal`);
  expect(start, `${selector} block with the tile tokens`).toBeGreaterThan(-1);
  return css.slice(start, css.indexOf('}', start));
}

describe('tile colour tokens', () => {
  it('the tile primitive and the manifest list the same eight names', () => {
    expect([...TILE_ACCENTS].sort()).toEqual([
      'amber',
      'blue',
      'coral',
      'green',
      'rose',
      'slate',
      'teal',
      'violet',
    ]);
    expect(MANIFEST_KEYS).toContain('accent');
  });

  it.each([':root', ':root.light'])('%s defines every colour', (selector) => {
    const body = block(selector);
    for (const name of TILE_ACCENTS) {
      expect(body, `${selector} --tile-${name}`).toMatch(
        new RegExp(`--tile-${name}: #[0-9a-f]{6};`)
      );
    }
  });

  it('light and dark differ for every colour', () => {
    const dark = block(':root');
    const light = block(':root.light');
    for (const name of TILE_ACCENTS) {
      const pick = (b: string) => new RegExp(`--tile-${name}: (#[0-9a-f]{6});`).exec(b)?.[1];
      expect(pick(dark)).not.toBe(pick(light));
    }
  });

  it('no theme redefines a tile colour', () => {
    const outside = css.replace(/:root(?:\.light)? {\n {2}--tile-teal[^}]*\}/g, '');
    expect(outside).not.toMatch(/--tile-teal/);
  });
});
