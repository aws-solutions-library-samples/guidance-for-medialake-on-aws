/**
 * Bulk preset-upgrade planning.
 *
 * The dialog is a shell; the risk is entirely here, and it is of two kinds:
 *
 * 1. **Which instances get touched.** Matching on a bare preset id would re-point
 *    instances at a preset they were never configured from, because an id is unique only
 *    within an origin — a tenant copy and the system preset it came from share one.
 * 2. **What gets written.** `PATCH /pipelines/{id}` REPLACES the whole configuration and
 *    its request models are `extra="forbid"`, so a payload built by spreading the record
 *    the API returned either erases live data or 400s. Both are silent from the caller's
 *    side, which is why the shape is pinned field by field below.
 */

import { describe, expect, it } from 'vitest';

import type { NodeConfig, Pipeline } from '@/features/pipelines/types';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { buildUpgradedConfiguration, planPresetUpgrade, targetMarker } from '../presetUpgradePlan';

function preset(over: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    name: 'Web proxy 720p',
    description: '',
    icon: '',
    origin: 'platform',
    ownerTenantId: null,
    tags: [],
    partial: false,
    configuration: { codec: 'H_265', bitrate: 5000 },
    revision: 0,
    latestVersion: '2.0.0',
    copiedFrom: null,
    deprecated: false,
    createdBy: 'admin',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

function node(over: Partial<NodeConfig> = {}): NodeConfig {
  return {
    nodeType: 'mediaconvert-submit',
    instanceId: 'n_1',
    alias: 'transcode',
    category: 'flow',
    executionPattern: 'lambda',
    position: { x: 10, y: 20 },
    configuration: { codec: 'H_264', bitrate: 2000 },
    version: '2.2.0',
    sourcePresetId: 'web-proxy',
    sourcePresetVersion: '1.0.0',
    sourcePresetOrigin: 'platform',
    ...over,
  };
}

function pipeline(nodes: NodeConfig[], over: Partial<Pipeline> = {}): Pipeline {
  return {
    pipelineId: 'p_1',
    name: 'Ingest',
    description: '',
    status: 'active',
    active: true,
    currentVersion: 3,
    configuration: {
      nodes,
      edges: [{ id: 'e1', source: 'n_1', target: 'n_2', isPrimary: true }],
      settings: { autoStart: false, retryAttempts: 2, timeout: 600, maxConcurrentExecutions: 5 },
    },
    ...over,
  } as Pipeline;
}

describe('planPresetUpgrade — which instances are stale', () => {
  it('finds an instance on an older shared version', () => {
    const plan = planPresetUpgrade([pipeline([node()])], preset({ latestVersion: '2.0.0' }));

    expect(plan.instanceCount).toBe(1);
    expect(plan.entries).toHaveLength(1);
    expect(plan.entries[0]).toMatchObject({ pipelineId: 'p_1', pipelineName: 'Ingest' });
    expect(plan.entries[0].instances[0]).toEqual({
      instanceId: 'n_1',
      alias: 'transcode',
      recorded: 'v1.0.0',
    });
  });

  it('counts an already-current instance instead of listing it', () => {
    const plan = planPresetUpgrade(
      [pipeline([node({ sourcePresetVersion: '2.0.0' })])],
      preset({ latestVersion: '2.0.0' })
    );

    // Reported, not silent: "no pipeline uses this preset" and "all of them are already
    // current" are different answers and look identical as an empty list.
    expect(plan.entries).toHaveLength(0);
    expect(plan.currentCount).toBe(1);
  });

  it('uses revision, not version, on the tenant plane', () => {
    const tenantPreset = preset({ origin: 'tenant', latestVersion: null, revision: 5 });
    const plan = planPresetUpgrade(
      [
        pipeline([
          node({
            sourcePresetOrigin: 'tenant',
            sourcePresetVersion: null,
            sourcePresetRevision: 3,
          }),
          node({
            instanceId: 'n_2',
            alias: 'current',
            sourcePresetOrigin: 'tenant',
            sourcePresetVersion: null,
            sourcePresetRevision: 5,
          }),
        ]),
      ],
      tenantPreset
    );

    expect(plan.instanceCount).toBe(1);
    expect(plan.entries[0].instances[0].recorded).toBe('rev 3');
    expect(plan.currentCount).toBe(1);
  });

  it('never matches across origins', () => {
    // The whole reason the used-by projection stores `presetId@origin`: a tenant COPY of
    // a system preset keeps the id, and upgrading it from the system preset would
    // overwrite a configuration the tenant deliberately diverged.
    const plan = planPresetUpgrade(
      [pipeline([node({ sourcePresetOrigin: 'tenant', sourcePresetRevision: 1 })])],
      preset({ origin: 'platform' })
    );

    expect(plan.instanceCount).toBe(0);
    expect(plan.currentCount).toBe(0);
  });

  it('ignores nodes with no preset provenance at all', () => {
    const plan = planPresetUpgrade(
      [
        pipeline([
          node({ sourcePresetId: undefined, sourcePresetOrigin: undefined }),
          node({ instanceId: 'n_2', sourcePresetId: 'other-preset' }),
        ]),
      ],
      preset()
    );

    expect(plan.instanceCount).toBe(0);
    expect(plan.currentCount).toBe(0);
  });

  it('contributes nothing for a pipeline whose configuration was not read', () => {
    // The LIST payload omits `configuration`. Treating that as "no stale instances"
    // would under-report the plan and quietly leave pipelines behind.
    const plan = planPresetUpgrade([{ pipelineId: 'p_9', name: 'Unread' } as Pipeline], preset());

    expect(plan.entries).toHaveLength(0);
    expect(plan.currentCount).toBe(0);
  });

  it('groups several stale instances under one pipeline', () => {
    const plan = planPresetUpgrade(
      [pipeline([node(), node({ instanceId: 'n_2', alias: 'transcode_2' })])],
      preset()
    );

    expect(plan.entries).toHaveLength(1);
    expect(plan.entries[0].instances).toHaveLength(2);
    expect(plan.instanceCount).toBe(2);
  });
});

describe('targetMarker', () => {
  it('reads as a version on a shared preset and a revision on a tenant one', () => {
    expect(targetMarker(preset({ latestVersion: '2.0.0' }))).toBe('v2.0.0');
    expect(targetMarker(preset({ origin: 'tenant', latestVersion: null, revision: 7 }))).toBe(
      'rev 7'
    );
  });

  it('falls back to the authored node version when a shared preset has published none', () => {
    expect(targetMarker(preset({ latestVersion: null }))).toBe('v2.2.0');
  });
});

describe('buildUpgradedConfiguration — the payload', () => {
  it('applies the preset configuration and refreshes provenance on stale nodes', () => {
    const config = buildUpgradedConfiguration([pipeline([node()])][0], preset());

    expect(config.nodes[0].configuration).toEqual({ codec: 'H_265', bitrate: 5000 });
    expect(config.nodes[0].sourcePresetVersion).toBe('2.0.0');
    expect(config.nodes[0].sourcePresetOrigin).toBe('platform');
    // The refreshed provenance is what stops the chip nudging about an upgrade that has
    // already happened.
    expect(config.nodes[0].sourcePresetId).toBe('web-proxy');
  });

  it('overlays rather than replaces for a partial preset', () => {
    const config = buildUpgradedConfiguration(
      pipeline([node()]),
      preset({ partial: true, configuration: { bitrate: 9000 } })
    );

    // Same semantics as the picker and the chip: bulk and single-instance must not
    // disagree about what "apply" means.
    expect(config.nodes[0].configuration).toEqual({ codec: 'H_264', bitrate: 9000 });
  });

  it('leaves an unrelated node untouched but still round-trips it', () => {
    const other = node({
      instanceId: 'n_2',
      alias: 'notify',
      sourcePresetId: undefined,
      sourcePresetVersion: undefined,
      sourcePresetOrigin: undefined,
      configuration: { channel: 'ops' },
    });
    const config = buildUpgradedConfiguration(pipeline([node(), other]), preset());

    const untouched = config.nodes.find((n) => n.instanceId === 'n_2');
    expect(untouched).toEqual({
      instanceId: 'n_2',
      nodeType: 'mediaconvert-submit',
      alias: 'notify',
      category: 'flow',
      executionPattern: 'lambda',
      configuration: { channel: 'ops' },
      position: { x: 10, y: 20 },
      version: '2.2.0',
    });
  });

  it('emits only the fields the request model declares', () => {
    // The request models are `extra="forbid"`, so the payload is built from a named
    // list rather than spread from the stored record — a field added to `NodeConfig`
    // for the canvas's benefit must not silently start 400-ing every upgrade.
    const config = buildUpgradedConfiguration(pipeline([node()]), preset());

    expect(Object.keys(config.nodes[0]).sort()).toEqual([
      'alias',
      'category',
      'configuration',
      'executionPattern',
      'instanceId',
      'nodeType',
      'position',
      'sourcePresetId',
      'sourcePresetOrigin',
      'sourcePresetRevision',
      'sourcePresetVersion',
      'version',
    ]);
  });

  it('allowlists settings, so a pipeline with identity settings does not 400', () => {
    // `PipelineSettings` also carries `identity`, which `PipelineSettingsRequest` does
    // not declare and `extra="forbid"` therefore rejects. Forwarding settings as read is
    // how a save breaks on precisely the identity-resolving pipelines. `autoStart` on an
    // older stored row is dropped too: the request model refuses anything but false.
    const withIdentity = pipeline([node()]);
    withIdentity.configuration.settings = {
      autoStart: false,
      retryAttempts: 3,
      timeout: 3600,
      maxConcurrentExecutions: 40,
      identity: { mode: 'resolve' },
    };

    const config = buildUpgradedConfiguration(withIdentity, preset());

    expect(config.settings).toEqual({
      retryAttempts: 3,
      timeout: 3600,
      maxConcurrentExecutions: 40,
    });
  });

  it('forwards edges verbatim, including isPrimary', () => {
    const config = buildUpgradedConfiguration(pipeline([node()]), preset());

    // Re-deriving edges is how a Save silently demotes the primary edge of every
    // multi-input node, handing it the wrong `inputs.data`.
    expect(config.edges).toEqual([{ id: 'e1', source: 'n_1', target: 'n_2', isPrimary: true }]);
  });

  it('forwards a retry policy even though the API currently discards it', () => {
    // `create_pipeline`, `update_pipeline` and `validate_pipeline` all hardcode
    // `retry_policy=None`, so nothing can set one through the API today. Sending it
    // anyway costs nothing and means this stops losing the field the moment that is
    // fixed, rather than becoming a second place to fix.
    const config = buildUpgradedConfiguration(
      pipeline([node({ retryPolicy: { maxAttempts: 5, backoffRate: 2, intervalSeconds: 30 } })]),
      preset()
    );

    expect(config.nodes[0].retryPolicy).toEqual({
      maxAttempts: 5,
      backoffRate: 2,
      intervalSeconds: 30,
    });
  });

  it('emits no provenance keys for a node that has none', () => {
    const config = buildUpgradedConfiguration(
      pipeline([node({ sourcePresetId: undefined, sourcePresetOrigin: undefined })]),
      preset()
    );

    // Not `null`s: the payload for a preset-less node should stay byte-identical to what
    // the canvas would send, which omits the keys entirely.
    expect(config.nodes[0]).not.toHaveProperty('sourcePresetId');
    expect(config.nodes[0]).not.toHaveProperty('sourcePresetOrigin');
  });

  it('does not mutate the pipeline it was given', () => {
    const source = pipeline([node()]);
    const before = JSON.stringify(source);

    buildUpgradedConfiguration(source, preset());

    // The dialog holds these records in the React Query cache; mutating one would edit
    // data every other reader of that query shares.
    expect(JSON.stringify(source)).toBe(before);
  });
});

describe('an imported pipeline cannot vouch for a tenant preset id', () => {
  /**
   * The hole this closes is in the wire format, not in this module.
   *
   * A template's per-node provenance survives import verbatim — the templates shaping
   * code (`body_render.py::shape_for_destination`) keeps `nodes`/`edges`/`settings` and
   * filters nothing INSIDE a node — but a preset id is unique only within a tenant. So an
   * imported node saying "configured from `web-proxy`, origin `tenant`" resolves, in the
   * importing tenant, to whatever their own `web-proxy` is: a different preset.
   *
   * On one chip that is a wrong sentence. In a bulk upgrade it would be N nodes
   * overwritten with an unrelated preset's configuration, which is the kind of mistake a
   * plan must not be able to make.
   */
  const tenantPreset = preset({ origin: 'tenant', latestVersion: null, revision: 9 });
  const importedNode = node({
    sourcePresetOrigin: 'tenant',
    sourcePresetVersion: null,
    sourcePresetRevision: 1,
  });

  it('excludes and counts it rather than upgrading it', () => {
    const imported = pipeline([importedNode], { sourceTemplateId: 'tmpl_1' });
    const plan = planPresetUpgrade([imported], tenantPreset);

    expect(plan.instanceCount).toBe(0);
    expect(plan.foreignCount).toBe(1);
    // Not counted as current either — "already up to date" would be a claim about a
    // preset we cannot prove this node refers to.
    expect(plan.currentCount).toBe(0);
  });

  it('still upgrades the same instance in a hand-built pipeline', () => {
    const handBuilt = pipeline([importedNode]);
    const plan = planPresetUpgrade([handBuilt], tenantPreset);

    // Nothing is wrong with a tenant reference per se; it is the import that makes the
    // id unverifiable.
    expect(plan.instanceCount).toBe(1);
    expect(plan.foreignCount).toBe(0);
  });

  it('leaves SHARED provenance in an imported pipeline alone', () => {
    const imported = pipeline([node()], { sourceTemplateId: 'tmpl_1' });
    const plan = planPresetUpgrade([imported], preset({ latestVersion: '2.0.0' }));

    // `system`/`platform` ids are cross-tenant by construction, so the same id means
    // the same preset everywhere — an import changes nothing about them.
    expect(plan.instanceCount).toBe(1);
    expect(plan.foreignCount).toBe(0);
  });

  it('the payload builder applies the same guard as the plan', () => {
    const imported = pipeline([importedNode], { sourceTemplateId: 'tmpl_1' });
    const config = buildUpgradedConfiguration(imported, tenantPreset);

    // A plan that excluded the node and a payload that rewrote it anyway would be the
    // worst of both: the dialog would promise not to touch it and then overwrite it.
    expect(config.nodes[0].configuration).toEqual({ codec: 'H_264', bitrate: 2000 });
    expect(config.nodes[0].sourcePresetRevision).toBe(1);
  });
});
