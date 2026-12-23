import { describe, expect, it } from 'vitest';
import { completionsFor, referenceFor, referencedNames, tokenize } from '../template';

describe('tokenize', () => {
  it('classifies every construct of the template language', () => {
    const kinds = tokenize(
      '{{role "system"}}Hi {{name}} {{media photo}} {{#each shots}}{{this.label}}{{/each}}{{cache}}{{outputSchema}}{{voice narrator}}{{oops'
    ).map((t) => t.kind);
    expect(kinds).toEqual([
      'role',
      'text',
      'variable',
      'text',
      'media',
      'text',
      'block',
      'variable',
      'block',
      'cache',
      'output',
      'media',
      'text',
    ]);
  });

  it('marks an unknown tag bad instead of dropping it', () => {
    expect(tokenize('{{> partial}}')[0].kind).toBe('bad');
  });
});

describe('referencedNames', () => {
  it('collects root names once, in order, ignoring this and @index', () => {
    expect(
      referencedNames(
        '{{media photo}} {{name}} {{#each shots}}{{this}} {{@index}} {{name}}{{/each}} {{meta.title}}'
      )
    ).toEqual(['photo', 'name', 'shots', 'meta']);
  });
});

describe('referenceFor / completionsFor', () => {
  it('places each variable type with its own tag', () => {
    expect(referenceFor('photo', 'image')).toBe('{{media photo}}');
    expect(referenceFor('narrator', 'voice')).toBe('{{voice narrator}}');
    expect(referenceFor('shots', 'list')).toContain('{{#each shots}}');
    expect(referenceFor('tone', 'text')).toBe('{{tone}}');
  });

  it('filters variables and constructs by the typed prefix', () => {
    const labels = completionsFor(
      [
        { name: 'photo', type: 'image' },
        { name: 'tone', type: 'text' },
      ],
      'p'
    ).map((c) => c.label);
    expect(labels).toEqual(['photo']);
    expect(completionsFor([], 'ro').map((c) => c.label)).toEqual([
      'role "system"',
      'role "user"',
      'role "assistant"',
    ]);
  });
});
