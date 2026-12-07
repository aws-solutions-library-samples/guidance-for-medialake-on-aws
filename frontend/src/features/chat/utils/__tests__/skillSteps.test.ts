/**
 * A skill load is a step in the chat. The visual walkthrough on dev showed it as a
 * generic "Skills" tool with raw arguments; it should say which skill was used.
 */
import { describe, expect, it } from 'vitest';

import { skillStepLabel } from '../skillSteps';

const t = (key: string, opts?: Record<string, unknown>) =>
  `${key}|${Object.entries(opts ?? {})
    .filter(([k]) => k !== 'defaultValue')
    .map(([k, v]) => `${k}=${String(v)}`)
    .join(',')}`;

describe('skillStepLabel', () => {
  it('names the skill the assistant loaded', () => {
    expect(skillStepLabel('skills', { skill_name: 'asset-discovery' }, t)).toBe(
      'chat:TOOLS.SKILL_LOADED|name=asset-discovery'
    );
  });

  it('names the reference file and its skill', () => {
    expect(
      skillStepLabel(
        'read_skill_reference',
        { skill_name: 'asset-discovery', path: 'references/a.md' },
        t
      )
    ).toBe('chat:TOOLS.SKILL_REFERENCE_READ|path=references/a.md,name=asset-discovery');
  });

  it('leaves every other tool, and a skill call without a name, to the default label', () => {
    expect(skillStepLabel('medialake-api___search_assets', { q: 'x' }, t)).toBeNull();
    expect(skillStepLabel('skills', {}, t)).toBeNull();
    expect(skillStepLabel('skills', undefined, t)).toBeNull();
  });
});
