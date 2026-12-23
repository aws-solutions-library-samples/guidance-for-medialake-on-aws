import { describe, expect, it } from 'vitest';
import { landingFor } from '../landing';
import { frameFor, isSpacePath, spaceHref, spaceIdFromPath } from '../paths';
import { openableSpaces } from '../openable';

describe('landingFor', () => {
  it('no openable Space: the empty screen', () => {
    expect(landingFor([])).toEqual({ kind: 'empty' });
    expect(landingFor([], 'agents')).toEqual({ kind: 'empty' });
  });

  it('one openable Space: straight in, whatever was used last', () => {
    expect(landingFor(['agents'])).toEqual({ kind: 'space', spaceId: 'agents' });
    expect(landingFor(['agents'], 'library')).toEqual({ kind: 'space', spaceId: 'agents' });
    expect(landingFor(['agents', 'agents'])).toEqual({ kind: 'space', spaceId: 'agents' });
  });

  it('several: the launcher the first time', () => {
    expect(landingFor(['agents', 'library'])).toEqual({ kind: 'launcher' });
    expect(landingFor(['agents', 'library'], null)).toEqual({ kind: 'launcher' });
  });

  it('several: the last-used Space while it is still openable, else the launcher', () => {
    expect(landingFor(['agents', 'library'], 'library')).toEqual({
      kind: 'space',
      spaceId: 'library',
    });
    expect(landingFor(['agents', 'library'], 'console')).toEqual({ kind: 'launcher' });
  });
});

describe('paths', () => {
  it.each([
    ['/s', true],
    ['/s/', true],
    ['/s/agents', true],
    ['/s/agents/a/b', true],
    // The router matches path segments without case, so the frame must too.
    ['/S/agents/', true],
    ['/S/agents', true],
    ['/S', true],
    ['/', false],
    ['/search', false],
    ['/settings/users', false],
    ['/sx/agents', false],
    ['/spaces', false],
    ['/chat/abc', false],
  ])('%s is a Space path: %s', (path, expected) => {
    expect(isSpacePath(path)).toBe(expected);
  });

  it('reads the Space id segment', () => {
    expect(spaceIdFromPath('/s/agents/a/b')).toBe('agents');
    expect(spaceIdFromPath('/s/agents')).toBe('agents');
    expect(spaceIdFromPath('/s/')).toBeNull();
    expect(spaceIdFromPath('/s')).toBeNull();
    expect(spaceIdFromPath('/search')).toBeNull();
    // The `/s` segment is matched without case; the id keeps its case.
    expect(spaceIdFromPath('/S/agents/')).toBe('agents');
    expect(spaceIdFromPath('/S/Agents')).toBe('Agents');
    expect(spaceIdFromPath('/S/')).toBeNull();
  });

  it('builds a Space path', () => {
    expect(spaceHref('agents')).toBe('/s/agents/');
    expect(spaceHref('agents', 'a/b')).toBe('/s/agents/a/b');
    expect(spaceHref('agents', '/a')).toBe('/s/agents/a');
  });
});

describe('frameFor', () => {
  it.each([
    ['/s/agents/', 'space'],
    ['/S/agents', 'space'],
    ['/s', 'space'],
    ['/spaces', 'shell'],
    ['/spaces/', 'shell'],
    ['/SPACES', 'shell'],
    ['/me', 'shell'],
    ['/me/agents', 'shell'],
    ['/me/agents/', 'shell'],
    ['/help', 'shell'],
    ['/help/setup', 'shell'],
    ['/chat/abc', 'shell'],
    ['/interrupts/i-1', 'shell'],
    ['/oauth/callback', 'shell'],
    ['/integrations/oauth/callback', 'shell'],
    // Everything else is Console's, gated.
    ['/', 'console'],
    ['/chat', 'console'],
    ['/chat/', 'console'],
    ['/chat/a/b', 'console'],
    ['/interrupts', 'console'],
    ['/me/other', 'console'],
    ['/mex', 'console'],
    ['/helpful', 'console'],
    ['/spacesx', 'console'],
    ['/settings/oauth/callback', 'console'],
    ['/oauth/callback/x', 'console'],
    ['/assets/abc', 'console'],
    ['/search', 'console'],
  ])('%s is %s', (path, frame) => {
    expect(frameFor(path)).toBe(frame);
  });
});

describe('openableSpaces', () => {
  const ids = ['agents', 'console', 'library'];

  it('keeps only the Spaces whose own entry permission the claims grant', () => {
    expect(openableSpaces(ids, ['spaces.agents:open'])).toEqual(['agents']);
    expect(openableSpaces(ids, ['spaces.console:open', 'spaces.library:open'])).toEqual([
      'console',
      'library',
    ]);
  });

  it('the tenant wildcard opens every Space; the platform wildcard none', () => {
    expect(openableSpaces(ids, ['*:*'])).toEqual(ids);
    expect(openableSpaces(ids, ['platform.*:*'])).toEqual([]);
  });

  it('never lets one Space open another, or another action open the Space', () => {
    expect(openableSpaces(ids, ['spaces.agents-two:open'])).toEqual([]);
    expect(openableSpaces(ids, ['spaces.console:read'])).toEqual([]);
    expect(openableSpaces(ids, undefined)).toEqual([]);
    expect(openableSpaces(ids, [])).toEqual([]);
  });
});
