/**
 * The placement-policy helpers: roles per strategy and the
 * placement-change body built from the editor form.
 */

import { describe, expect, it } from 'vitest';
import { buildPolicy, membersFor, toWaveRows } from '../components/placementPolicy';

const m = (locationId: string, role = 'active') => ({
  locationId,
  profile: 'p',
  driver: 'sagemaker-async',
  imageKey: 'sagemaker-serving-v1#amd64',
  role,
  priority: 0,
  weight: 1,
});

const form = (over: Partial<Parameters<typeof buildPolicy>[0]> = {}) => ({
  strategy: 'active-passive',
  members: [m('home'), m('loc-a', 'passive')],
  minReady: 1,
  onPartialFailure: 'keep-successful',
  followLocationSet: false,
  failoverMode: 'none',
  unhealthyFor: '',
  planDeadline: 'PT8H',
  waves: [{ name: 'all', members: '*', deadline: 'PT8H', bake: '' }],
  maxFailed: '',
  maxErrorRate: '',
  window: '',
  jurisdictions: '',
  residencyTags: '',
  transferGb: '',
  latencyMs: '',
  monthlyUsd: '',
  ...over,
});

describe('membersFor', () => {
  it('active-passive keeps the first member active and orders the rest by priority', () => {
    const got = membersFor('active-passive', [m('home'), m('loc-a'), m('loc-b')]);
    expect(got.map((x) => [x.role, x.priority])).toEqual([
      ['active', 0],
      ['passive', 1],
      ['passive', 2],
    ]);
  });

  it('single keeps only the first member', () => {
    expect(membersFor('single', [m('home'), m('loc-a')]).map((x) => x.locationId)).toEqual([
      'home',
    ]);
  });
});

describe('buildPolicy', () => {
  it('leaves empty constraints and thresholds out, so they stay unconstrained', () => {
    const got = buildPolicy(form());
    expect(got.constraints).toEqual({});
    expect(got.rollout.abort).toEqual({});
    expect(got.failover).toEqual({ mode: 'none' });
  });

  it('parses lists and numbers and names wave members', () => {
    const got = buildPolicy(
      form({
        waves: [
          { name: 'canary', members: 'loc-a', deadline: 'PT2H', bake: 'PT30M' },
          { name: 'rest', members: ' * ', deadline: 'PT6H', bake: '' },
        ],
        jurisdictions: 'EU, UK',
        transferGb: '50',
        latencyMs: 'not a number',
        maxErrorRate: '2.5',
        unhealthyFor: 'PT5M',
      })
    );
    expect(got.rollout.waves).toEqual([
      { name: 'canary', members: ['loc-a'], deadline: 'PT2H', bake: 'PT30M' },
      { name: 'rest', members: '*', deadline: 'PT6H' },
    ]);
    expect(got.constraints).toEqual({
      allowedJurisdictions: ['EU', 'UK'],
      maxCrossRegionTransferGBPerDay: 50,
    });
    expect(got.rollout.abort).toEqual({ maxErrorRatePct: 2.5 });
    expect(got.failover).toEqual({ mode: 'none', unhealthyFor: 'PT5M' });
  });
});

describe('toWaveRows', () => {
  it('starts from one wave over every member when the policy names none', () => {
    expect(toWaveRows(undefined)).toEqual([
      { name: 'all', members: '*', deadline: 'PT8H', bake: '' },
    ]);
  });
});
