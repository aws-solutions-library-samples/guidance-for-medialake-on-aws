/**
 * Pure helpers behind the placement-policy editor: roles per strategy, the form's
 * wave rows, and the `placement-change` body the form describes.
 */

import type {
  RuntimePlacementConstraints,
  RuntimePlacementMember,
  RuntimePlacementPolicyBody,
  RuntimePolicyWave,
} from '../types';

export interface WaveRow {
  name: string;
  members: string;
  deadline: string;
  bake: string;
}

const splitList = (s: string): string[] =>
  s
    .split(',')
    .map((x) => x.trim())
    .filter(Boolean);

const optionalNumber = (s: string): number | undefined => {
  if (s.trim() === '') return undefined;
  const n = Number(s);
  return Number.isFinite(n) ? n : undefined;
};

/** Members with the roles a strategy needs, in the policy's order. */
export function membersFor(
  strategy: string,
  members: RuntimePlacementMember[]
): RuntimePlacementMember[] {
  if (strategy === 'single') return members.slice(0, 1).map((m) => ({ ...m, role: 'active' }));
  if (strategy === 'active-active')
    return members.map((m) => ({ ...m, role: 'active', priority: 0 }));
  return members.map((m, n) =>
    n === 0 ? { ...m, role: 'active', priority: 0 } : { ...m, role: 'passive', priority: n }
  );
}

export function toWaveRows(waves: RuntimePolicyWave[] | undefined): WaveRow[] {
  const list: RuntimePolicyWave[] =
    waves && waves.length > 0 ? waves : [{ name: 'all', members: '*', deadline: 'PT8H' }];
  return list.map((w) => ({
    name: w.name,
    members: w.members === '*' ? '*' : (w.members as string[]).join(', '),
    deadline: w.deadline,
    bake: w.bake ?? '',
  }));
}

/** The placement-policy body the form describes; empty constraint fields are unconstrained. */
export function buildPolicy(form: {
  strategy: string;
  members: RuntimePlacementMember[];
  minReady: number;
  onPartialFailure: string;
  followLocationSet: boolean;
  failoverMode: string;
  unhealthyFor: string;
  planDeadline: string;
  waves: WaveRow[];
  maxFailed: string;
  maxErrorRate: string;
  window: string;
  jurisdictions: string;
  residencyTags: string;
  transferGb: string;
  latencyMs: string;
  monthlyUsd: string;
}): RuntimePlacementPolicyBody {
  const constraints: RuntimePlacementConstraints = {};
  if (form.jurisdictions.trim()) constraints.allowedJurisdictions = splitList(form.jurisdictions);
  if (form.residencyTags.trim()) constraints.allowedResidencyTags = splitList(form.residencyTags);
  const transfer = optionalNumber(form.transferGb);
  if (transfer !== undefined) constraints.maxCrossRegionTransferGBPerDay = transfer;
  const latency = optionalNumber(form.latencyMs);
  if (latency !== undefined) constraints.maxAddedLatencyMs = latency;
  const monthly = optionalNumber(form.monthlyUsd);
  if (monthly !== undefined) constraints.maxMonthlyCostUsd = monthly;
  const abort: RuntimePlacementPolicyBody['rollout']['abort'] = {};
  const failed = optionalNumber(form.maxFailed);
  if (failed !== undefined) abort.maxFailedDeployments = failed;
  const rate = optionalNumber(form.maxErrorRate);
  if (rate !== undefined) abort.maxErrorRatePct = rate;
  if (form.window.trim()) abort.window = form.window.trim();
  return {
    strategy: form.strategy,
    members: membersFor(form.strategy, form.members),
    minReady: form.minReady,
    onPartialFailure: form.onPartialFailure,
    followLocationSet: form.followLocationSet,
    failover: {
      mode: form.failoverMode,
      ...(form.unhealthyFor.trim() ? { unhealthyFor: form.unhealthyFor.trim() } : {}),
    },
    rollout: {
      planDeadline: form.planDeadline.trim() || 'PT8H',
      abort,
      waves: form.waves.map((w) => ({
        name: w.name.trim(),
        members: w.members.trim() === '*' ? '*' : splitList(w.members),
        deadline: w.deadline.trim(),
        ...(w.bake.trim() ? { bake: w.bake.trim() } : {}),
      })),
    },
    constraints,
  };
}
