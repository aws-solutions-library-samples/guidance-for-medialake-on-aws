/**
 * Skills on the Agent Skills standard, the browser side.
 *
 * The name follows the specification's rules and is fixed at create. An import
 * takes a SKILL.md and its reference files; a reference is a text file under
 * references/. A skill's requested tools are a request: the page says which of
 * them an agent does not have.
 */
import { describe, it, expect } from 'vitest';
import {
  SKILL_NAME_MAX,
  isSkillName,
  missingTools,
  skillNameFrom,
  splitSkillFiles,
} from '../skillStandard';

describe('skill names', () => {
  it('accepts the specification\u2019s names only', () => {
    for (const ok of ['pdf', 'asset-discovery', 'a1-b2', 'x'.repeat(SKILL_NAME_MAX)]) {
      expect(isSkillName(ok)).toBe(true);
    }
    for (const bad of ['', 'PDF', '-pdf', 'pdf-', 'pdf--x', 'pdf_x', 'pdf x', 'x'.repeat(65)]) {
      expect(isSkillName(bad)).toBe(false);
    }
  });

  it('suggests a name from free text', () => {
    expect(skillNameFrom('Asset Triage')).toBe('asset-triage');
    expect(skillNameFrom('  Clip  Review (v2) ')).toBe('clip-review-v2');
    expect(skillNameFrom('x'.repeat(80))).toBe('x'.repeat(64));
  });
});

describe('importing files', () => {
  it('takes SKILL.md and the text references under references/', () => {
    const { skillMd, references, refused } = splitSkillFiles([
      { path: 'asset-triage/SKILL.md', content: '---\nname: asset-triage\n---\nbody' },
      { path: 'asset-triage/references/types.md', content: 'Video.' },
      { path: 'asset-triage/references/notes.txt', content: 'Notes.' },
      { path: 'asset-triage/scripts/run.py', content: 'print()' },
      { path: 'asset-triage/assets/logo.png', content: '' },
      { path: 'asset-triage/references/deep/x.md', content: '' },
    ]);
    expect(skillMd).toContain('name: asset-triage');
    expect(references).toEqual([
      { path: 'references/notes.txt', content: 'Notes.' },
      { path: 'references/types.md', content: 'Video.' },
    ]);
    expect(refused.sort()).toEqual([
      'asset-triage/assets/logo.png',
      'asset-triage/references/deep/x.md',
      'asset-triage/scripts/run.py',
    ]);
  });

  it('takes loose .md and .txt files picked next to SKILL.md as references', () => {
    // A file picker (not a folder picker) gives bare names; the walkthrough on dev
    // showed style.md skipped as "not under references/".
    const out = splitSkillFiles([
      { path: 'SKILL.md', content: 'md' },
      { path: 'style.md', content: 's' },
      { path: 'notes.txt', content: 'n' },
      { path: 'run.py', content: 'p' },
      { path: 'Bad Name.md', content: 'b' },
    ]);
    expect(out.skillMd).toBe('md');
    expect(out.references).toEqual([
      { path: 'references/notes.txt', content: 'n' },
      { path: 'references/style.md', content: 's' },
    ]);
    expect(out.refused).toEqual(['run.py', 'Bad Name.md']);
  });

  it('finds no SKILL.md when there is none', () => {
    expect(splitSkillFiles([{ path: 'readme.md', content: 'x' }]).skillMd).toBeNull();
  });
});

describe('requested tools', () => {
  it('lists the requested tools an agent lacks, in request order', () => {
    expect(missingTools(['a', 'b', 'c'], ['b'])).toEqual(['a', 'c']);
    expect(missingTools([], ['b'])).toEqual([]);
  });
});
