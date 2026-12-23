/**
 * JS conformance suite for the contracts library.
 *
 * Mirrors tests/test_schema_validation.py from the JS middleware's side:
 * validates with ajv 8 using the dedicated `Ajv2020` class — one draft per
 * instance (JSON Schema 2020-12 only), no $dynamicRef / $vocabulary usage.
 *
 * Run: node --test tests/schema-validation.test.mjs   (from contracts/)
 */

import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { Ajv2020 } from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';

const CONTRACTS_DIR = join(dirname(fileURLToPath(import.meta.url)), '..');
const EVENTS_DIR = join(CONTRACTS_DIR, 'events');
const FIXTURES_DIR = join(EVENTS_DIR, 'fixtures');
const ERRORS_DIR = join(CONTRACTS_DIR, 'errors');
const HEALTH_DIR = join(CONTRACTS_DIR, 'health');

const DRAFT_2020_12 = 'https://json-schema.org/draft/2020-12/schema';

const EVENT_CONTRACTS = {
  'node-run-started': ['node-run-started.schema.json', 'node-run-started.valid.json'],
  'step-failure-handled': ['step-failure-handled.schema.json', 'step-failure-handled.valid.json'],
  'node-run-completed': ['node-run-completed.schema.json', 'node-run-completed.valid.json'],
  // The reused shape (replay/reuse short-circuit): STEP_REUSED + provenance
  // fields. Covered separately because the executed-only fixture left the gate
  // blind to the reuse vocabulary.
  'node-run-completed-reused': [
    'node-run-completed.schema.json',
    'node-run-completed.reused.valid.json',
  ],
  'asset-metadata-updated': [
    'asset-metadata-updated.schema.json',
    'asset-metadata-updated.valid.json',
  ],
  'entity-metadata-updated': [
    'entity-metadata-updated.schema.json',
    'entity-metadata-updated.valid.json',
  ],
  'metadata-alias-updated': [
    'metadata-alias-updated.schema.json',
    'metadata-alias-updated.valid.json',
  ],
  'representation-registered': [
    'representation-registered.schema.json',
    'representation-registered.valid.json',
  ],
  'media-window-ready': ['media-window-ready.schema.json', 'media-window-ready.valid.json'],
  'asset-media-timeline-changed': [
    'asset-media-timeline-changed.schema.json',
    'asset-media-timeline-changed.valid.json',
  ],
  'asset-permanently-deleted': [
    'asset-permanently-deleted.schema.json',
    'asset-permanently-deleted.valid.json',
  ],
  // Source renditions: a snapshot write and an attach.
  'asset-source-renditions-changed': [
    'asset-source-renditions-changed.schema.json',
    'asset-source-renditions-changed.valid.json',
  ],
  'asset-source-renditions-changed-attach': [
    'asset-source-renditions-changed.schema.json',
    'asset-source-renditions-changed.attach.valid.json',
  ],
  // TAMS store events: the shared envelope of tams-event-envelope.
  'tams-flow-segments-added': ['tams-flow-segments-added.schema.json', 'tams-flow-segments-added.valid.json'],
  'tams-flow-segments-deleted': ['tams-flow-segments-deleted.schema.json', 'tams-flow-segments-deleted.valid.json'],
  'tams-flow-created': ['tams-flow-created.schema.json', 'tams-flow-created.valid.json'],
  'tams-flow-updated': ['tams-flow-updated.schema.json', 'tams-flow-updated.valid.json'],
  'tams-flow-deleted': ['tams-flow-deleted.schema.json', 'tams-flow-deleted.valid.json'],
  'tams-source-created': ['tams-source-created.schema.json', 'tams-source-created.valid.json'],
  'tams-source-updated': ['tams-source-updated.schema.json', 'tams-source-updated.valid.json'],
  'tams-source-deleted': ['tams-source-deleted.schema.json', 'tams-source-deleted.valid.json'],
  'tams-source-watched': ['tams-source-watched.schema.json', 'tams-source-watched.valid.json'],
  'tams-source-idle': ['tams-source-idle.schema.json', 'tams-source-idle.valid.json'],
  'tams-renditions-refresh-due': ['tams-renditions-refresh-due.schema.json', 'tams-renditions-refresh-due.valid.json'],
  'tams-derived-source-created': [
    'tams-derived-source-created.schema.json',
    'tams-derived-source-created.valid.json',
  ],
  // Agent Fabric events. Each
  // schema carries the DetailBase fields plus the message's own fields; the
  // golden fixture is contracts/events/fixtures/<name>.valid.json, and the
  // <name>.invalid.json sibling is exercised by the Python suite
  // (test_agent_fabric_schemas.py).
  'agent-created': ['agent-created.schema.json', 'agent-created.valid.json'],
  'agent-version-published': [
    'agent-version-published.schema.json',
    'agent-version-published.valid.json',
  ],
  'agent-deleted': ['agent-deleted.schema.json', 'agent-deleted.valid.json'],
  'skill-created': ['skill-created.schema.json', 'skill-created.valid.json'],
  'skill-version-published': [
    'skill-version-published.schema.json',
    'skill-version-published.valid.json',
  ],
  'skill-deleted': ['skill-deleted.schema.json', 'skill-deleted.valid.json'],
  'model-profile-changed': [
    'model-profile-changed.schema.json',
    'model-profile-changed.valid.json',
  ],
  'tenant-agent-policy-updated': [
    'tenant-agent-policy-updated.schema.json',
    'tenant-agent-policy-updated.valid.json',
  ],
  'agent-task-completed': [
    'agent-task-completed.schema.json',
    'agent-task-completed.valid.json',
  ],
  'agent-human-review-needed': [
    'agent-human-review-needed.schema.json',
    'agent-human-review-needed.valid.json',
  ],
  'agent-interrupt-opened': [
    'agent-interrupt-opened.schema.json',
    'agent-interrupt-opened.valid.json',
  ],
  'agent-interrupt-resolved': [
    'agent-interrupt-resolved.schema.json',
    'agent-interrupt-resolved.valid.json',
  ],
  'agent-audit-recorded': [
    'agent-audit-recorded.schema.json',
    'agent-audit-recorded.valid.json',
  ],
  'webhook-received': ['webhook-received.schema.json', 'webhook-received.valid.json'],
  'trigger-rejected': ['trigger-rejected.schema.json', 'trigger-rejected.valid.json'],
  // Resource identity family: owner-emitted from the
  // nameRevision / tombstone rows via DynamoDB streams.
  'resource-renamed': ['resource-renamed.schema.json', 'resource-renamed.valid.json'],
  'entity-created': ['entity-created.schema.json', 'entity-created.valid.json'],
  'relationship-updated': ['relationship-updated.schema.json', 'relationship-updated.valid.json'],
  // Entity lifecycle family.
  'entity-trashed': ['entity-trashed.schema.json', 'entity-trashed.valid.json'],
  'entity-restored': ['entity-restored.schema.json', 'entity-restored.valid.json'],
  'entity-purging': ['entity-purging.schema.json', 'entity-purging.valid.json'],
  'entity-purged': ['entity-purged.schema.json', 'entity-purged.valid.json'],
  'entity-merged': ['entity-merged.schema.json', 'entity-merged.valid.json'],
  'resource-deleted': ['resource-deleted.schema.json', 'resource-deleted.valid.json'],
  // Collections redesign (T0.2).
  'collection-created': ['collection-created.schema.json', 'collection-created.valid.json'],
  'collection-updated': ['collection-updated.schema.json', 'collection-updated.valid.json'],
  'collection-moved': ['collection-moved.schema.json', 'collection-moved.valid.json'],
  'collection-deleted': ['collection-deleted.schema.json', 'collection-deleted.valid.json'],
  'collection-recovered': ['collection-recovered.schema.json', 'collection-recovered.valid.json'],
  'collection-purged': ['collection-purged.schema.json', 'collection-purged.valid.json'],
  'collection-access-changed': ['collection-access-changed.schema.json', 'collection-access-changed.valid.json'],
  'collection-granted': ['collection-granted.schema.json', 'collection-granted.valid.json'],
  'collection-grant-revoked': ['collection-grant-revoked.schema.json', 'collection-grant-revoked.valid.json'],
  'collection-owner-changed': ['collection-owner-changed.schema.json', 'collection-owner-changed.valid.json'],
  'collection-item-added': ['collection-item-added.schema.json', 'collection-item-added.valid.json'],
  'collection-item-removed': ['collection-item-removed.schema.json', 'collection-item-removed.valid.json'],
  'collection-rule-state-changed': ['collection-rule-state-changed.schema.json', 'collection-rule-state-changed.valid.json'],
  'saved-match-hit': ['saved-match-hit.schema.json', 'saved-match-hit.valid.json'],
  'saved-match-miss': ['saved-match-miss.schema.json', 'saved-match-miss.valid.json'],
  'saved-match-failed': ['saved-match-failed.schema.json', 'saved-match-failed.valid.json'],
  'saved-match-backfill-completed': ['saved-match-backfill-completed.schema.json', 'saved-match-backfill-completed.valid.json'],
  'document-indexed': ['document-indexed.schema.json', 'document-indexed.valid.json'],
  'document-deleted': ['document-deleted.schema.json', 'document-deleted.valid.json'],
  'entity-deleted': ['entity-deleted.schema.json', 'entity-deleted.valid.json'],
  'member-removed': ['member-removed.schema.json', 'member-removed.valid.json'],
  'user-deleted': ['user-deleted.schema.json', 'user-deleted.valid.json'],
  'team-deleted': ['team-deleted.schema.json', 'team-deleted.valid.json'],
};

// Event name -> [schema file, fixture file] that MUST fail validation: each TAMS event's
// invalid fixture drops event_group_id.
const EVENT_INVALID_CONTRACTS = {
  // Drops source_id and source_type: the graph worker cannot match the edge's tail.
  'relationship-updated': ['relationship-updated.schema.json', 'relationship-updated.invalid.json'],
  'tams-flow-segments-added': ['tams-flow-segments-added.schema.json', 'tams-flow-segments-added.invalid.json'],
  'tams-flow-segments-deleted': ['tams-flow-segments-deleted.schema.json', 'tams-flow-segments-deleted.invalid.json'],
  'tams-flow-created': ['tams-flow-created.schema.json', 'tams-flow-created.invalid.json'],
  'tams-flow-updated': ['tams-flow-updated.schema.json', 'tams-flow-updated.invalid.json'],
  'tams-flow-deleted': ['tams-flow-deleted.schema.json', 'tams-flow-deleted.invalid.json'],
  'tams-source-created': ['tams-source-created.schema.json', 'tams-source-created.invalid.json'],
  'tams-source-updated': ['tams-source-updated.schema.json', 'tams-source-updated.invalid.json'],
  'tams-source-deleted': ['tams-source-deleted.schema.json', 'tams-source-deleted.invalid.json'],
  'tams-source-watched': ['tams-source-watched.schema.json', 'tams-source-watched.invalid.json'],
  'tams-source-idle': ['tams-source-idle.schema.json', 'tams-source-idle.invalid.json'],
  'tams-renditions-refresh-due': ['tams-renditions-refresh-due.schema.json', 'tams-renditions-refresh-due.invalid.json'],
  'collection-created': ['collection-created.schema.json', 'collection-created.invalid.json'],
  'collection-access-changed': ['collection-access-changed.schema.json', 'collection-access-changed.invalid.json'],
  'collection-item-added': ['collection-item-added.schema.json', 'collection-item-added.invalid.json'],
  'saved-match-hit': ['saved-match-hit.schema.json', 'saved-match-hit.invalid.json'],
  'document-indexed': ['document-indexed.schema.json', 'document-indexed.invalid.json'],
};

const EXPECTED_ERROR_CLASSES = [
  'NodeThrottledError',
  'NodeTransientError',
  'NodePermanentError',
  'NodeTimeoutError',
  'NodeContractError',
  'NodeCredentialError',
];

const EXPECTED_CONSUMERS = [
  'node-middleware-python',
  'node-middleware-js',
  'entities-projector',
  'sfn-generator',
  // Health vocabulary bindings — one per runtime, each conformance-tested against
  // contracts/health/health-bands.json.
  'health-vocabulary-python',
  'health-vocabulary-node',
  'health-vocabulary-frontend',
  'interface-agent-runtime',
  'tams-client-interface',
  // The m2cv6 transcript document. Registered in consumers.json and in the
  // Python EXPECTED_CONSUMERS; the mjs list had drifted and omitted it.
  'diarization-transcript',
  // Agent Fabric consumers (events + cross-domain reads).
  'reviews-agent-events',
  'templates-lineage-events',
  'agents-task-callback',
  'notifications-agent-bridge',
  'audit-agent-events',
  'auth-run-auth-projection',
  'agents-cross-domain-reads',
  'templates-prompt-lineage',
  'prompts-bindings-projection',
  // Search cross-service event consumers (mirrors tests/test_schema_validation.py).
  'config-project-binding-revision',
  'search-derive-bindings',
  'search-reregister-saved-matches',
  // The platform reference (segments plan): three implementations of $defs/ref and its
  // canonical key, each asserting events/fixtures/ref-key.golden.json.
  'ref-key-python',
  'ref-key-node-core',
  'ref-key-frontend',
  // The canonical speech-transcript.v1 document (self-hosted speech models):
  // the MOSS serving container writes one window, the two nodes rewrite it asset-wide.
  'stitch-diarized-windows',
  'link-speakers-by-voiceprint',
  // Entity lifecycle event consumers: each runs a backend suite that
  // feeds the lifecycle fixtures through the real handler.
  'entities-search-indexer',
  'entities-embedding-worker',
  'entities-graph-sync',
  'entities-read-plane',
  'entities-activity-purge',
  'assets-entity-link-indexers',
  // Connector lifecycle events (producer conformance) and the assets storage-root projection.
  'connectors-lifecycle-producer',
  'assets-storage-root-projection',
  // Collections redesign event consumers and producers (T0.2).
  'collections-erasure-sweeper',
  'collections-event-relay',
  'config-tenant-erasure',
  'permissions-tenant-erasure',
  'collections-saved-match-consumer',
  'collections-path-rewrite',
  'collections-lifecycle-consumers',
  'auth-collection-access-projection',
  'auth-projection-erasure',
  'search-saved-match-erasure',
  'websocket-collection-realtime',
  'notifications-collection-grants',
  'audit-collection-events',
  'assets-collection-ids',
  'entities-collection-ids',
  'pipelines-collection-triggers',
  'search-saved-match-worker',
  'search-saved-match-backfill-worker',
  'assets-document-events-producer',
  'entities-document-events-producer',
  'tenants-users-teams-lifecycle-producers',
  // Kept in step with contracts/consumers.json and EXPECTED_CONSUMERS in
  // tests/test_schema_validation.py.
  'assets-project-namespace-eligibility',
  'assets-source-copy-tags',
  // Release flags (mirrors tests/test_schema_validation.py).
  'release-flags-python',
  'release-flags-frontend',
  'config-release-flags',
  'assets-storage-tiering-producer',
  'assets-representation-removal',
  'azure-notification-contract',
  'box-notification-contract',
  'connector-notification-contract',
  'gcs-notification-contract',
  'connectors-integration-authorization-consumer',
  'entities-project-schema-types',
  'entities-revalidate-views',
  'indexes-content-index-reconcile',
  'integrations-tams-probe',
  'integrations-token-refresh-producer',
  'node-conditions-frontend',
  'node-conditions-python',
  'notifications-integration-authorization-bridge',
  'reviews-identity-proposal-events',
  'tams-connector-translator',
  'tenants-activate-tenant',
  'webhooks-connector-ingress',
  // The tenant erasure consumers (assets, connectors, notifications).
  'assets-tenant-erasure',
  'connectors-tenant-erasure',
  'notifications-tenant-erasure',
];

const loadJson = (path) => JSON.parse(readFileSync(path, 'utf8'));
const clone = (value) => JSON.parse(JSON.stringify(value));

const allSchemaPaths = [
  ...readdirSync(EVENTS_DIR)
    .filter((f) => f.endsWith('.schema.json'))
    .map((f) => join(EVENTS_DIR, f)),
  ...readdirSync(ERRORS_DIR)
    .filter((f) => f.endsWith('.schema.json'))
    .map((f) => join(ERRORS_DIR, f)),
  ...readdirSync(HEALTH_DIR)
    .filter((f) => f.endsWith('.schema.json'))
    .map((f) => join(HEALTH_DIR, f)),
];

/** One Ajv2020 instance — one draft (2020-12) per instance, per the contract rules. */
function buildAjv() {
  const ajv = new Ajv2020({ strict: false, allErrors: true });
  addFormats(ajv);
  for (const path of allSchemaPaths) {
    ajv.addSchema(loadJson(path));
  }
  return ajv;
}

const ajv = buildAjv();

const validators = Object.fromEntries(
  Object.entries(EVENT_CONTRACTS).map(([name, [schemaFile]]) => {
    const { $id } = loadJson(join(EVENTS_DIR, schemaFile));
    return [name, ajv.getSchema($id)];
  }),
);

const fixtures = Object.fromEntries(
  Object.entries(EVENT_CONTRACTS).map(([name, [, fixtureFile]]) => [
    name,
    loadJson(join(FIXTURES_DIR, fixtureFile)),
  ]),
);

function* walk(node) {
  if (Array.isArray(node)) {
    for (const item of node) yield* walk(item);
  } else if (node && typeof node === 'object') {
    yield node;
    for (const value of Object.values(node)) yield* walk(value);
  }
}

// ---------------------------------------------------------------------------
// Schema well-formedness (AC 1, 8)
// ---------------------------------------------------------------------------

test('all schemas declare draft 2020-12 and an $id', () => {
  for (const path of allSchemaPaths) {
    const schema = loadJson(path);
    assert.equal(schema.$schema, DRAFT_2020_12, `${path} must declare draft 2020-12`);
    assert.ok(schema.$id, `${path} must declare an $id`);
  }
});

test('all schemas compile under Ajv2020', () => {
  for (const [name, validate] of Object.entries(validators)) {
    assert.equal(typeof validate, 'function', `${name} failed to compile`);
  }
});

test('no $dynamicRef / $dynamicAnchor / $vocabulary anywhere', () => {
  for (const path of allSchemaPaths) {
    const text = readFileSync(path, 'utf8');
    assert.ok(!text.includes('$dynamicRef'), `${path} uses forbidden $dynamicRef`);
    assert.ok(!text.includes('$dynamicAnchor'), `${path} uses forbidden $dynamicAnchor`);
    assert.ok(!text.includes('$vocabulary'), `${path} uses forbidden $vocabulary`);
  }
});

// ---------------------------------------------------------------------------
// Open-content validation (AC 5)
// ---------------------------------------------------------------------------

test('additionalProperties:false is forbidden across the library', () => {
  for (const path of allSchemaPaths) {
    for (const node of walk(loadJson(path))) {
      assert.notEqual(
        node.additionalProperties,
        false,
        `${path}: additionalProperties:false is forbidden (open-content contract)`,
      );
      assert.notEqual(
        node.unevaluatedProperties,
        false,
        `${path}: unevaluatedProperties:false is forbidden (open-content contract)`,
      );
    }
  }
});

test('unknown fields pass validation', () => {
  for (const [name, validate] of Object.entries(validators)) {
    const instance = clone(fixtures[name]);
    instance.x_totally_unknown_top_level = { nested: true };
    instance.detail.x_totally_unknown_detail_field = ['future', 'fields'];
    assert.ok(
      validate(instance),
      `${name}: unknown fields must pass: ${JSON.stringify(validate.errors)}`,
    );
  }
});

// ---------------------------------------------------------------------------
// Golden fixtures (AC 1)
// ---------------------------------------------------------------------------

for (const name of Object.keys(EVENT_CONTRACTS)) {
  test(`golden fixture validates: ${name}`, () => {
    const validate = validators[name];
    assert.ok(
      validate(fixtures[name]),
      `${name} golden fixture invalid: ${JSON.stringify(validate.errors)}`,
    );
  });
}

for (const [name, [schemaFile, fixtureFile]] of Object.entries(EVENT_INVALID_CONTRACTS)) {
  test(`invalid fixture is refused: ${name}`, () => {
    const validate = ajv.getSchema(loadJson(join(EVENTS_DIR, schemaFile)).$id);
    assert.ok(!validate(loadJson(join(FIXTURES_DIR, fixtureFile))), `${name} invalid fixture passed`);
  });
}

// ---------------------------------------------------------------------------
// Pipeline identity (AC 6)
// ---------------------------------------------------------------------------

test('pipeline identity requires exactly one of pipelineVersion | draftId', () => {
  const validate = ajv.getSchema(
    'https://example.com/contracts/events/common.defs.schema.json#/$defs/pipelineIdentity',
  );
  assert.ok(validate, 'pipelineIdentity $def not resolvable');

  const base = {
    pipelineId: 'pl-1',
    manifestDigest: `sha256:${'0'.repeat(64)}`,
  };

  assert.ok(validate({ ...base, pipelineVersion: 3 }));
  assert.ok(validate({ ...base, draftId: 'draft-1' }));
  assert.ok(!validate({ ...base }), 'neither variant must be invalid');
  assert.ok(!validate({ ...base, pipelineVersion: 3, draftId: 'draft-1' }), 'both must be invalid');
  assert.ok(!validate({ pipelineId: 'pl-1', pipelineVersion: 3 }), 'missing digest must be invalid');
});

// ---------------------------------------------------------------------------
// Join invariant: created_by_run_id == node_run_id (AC 7)
// ---------------------------------------------------------------------------

test('created_by_run_id joins node_run_id across event families', () => {
  const nodeRunId = fixtures['node-run-started'].detail.node_run_id;
  assert.equal(fixtures['node-run-completed'].detail.node_run_id, nodeRunId);
  assert.equal(fixtures['asset-metadata-updated'].detail.created_by_run_id, nodeRunId);
  assert.equal(fixtures['metadata-alias-updated'].detail.actor.run_id, nodeRunId);
  assert.equal(fixtures['representation-registered'].detail.produced_by.nodeRunId, nodeRunId);
});

test('metadata events require exactly one author field', () => {
  for (const name of ['asset-metadata-updated', 'entity-metadata-updated']) {
    const validate = validators[name];
    const base = clone(fixtures[name]);
    delete base.detail.created_by_run_id;
    delete base.detail.created_by;

    assert.ok(!validate(base), `${name}: authorless event must be invalid`);

    const withRun = clone(base);
    withRun.detail.created_by_run_id = 'nr-1';
    assert.ok(validate(withRun), `${name}: run-authored event must be valid`);

    const withUser = clone(base);
    withUser.detail.created_by = 'user-1';
    assert.ok(validate(withUser), `${name}: human-authored event must be valid`);

    const withBoth = clone(base);
    withBoth.detail.created_by_run_id = 'nr-1';
    withBoth.detail.created_by = 'user-1';
    assert.ok(!validate(withBoth), `${name}: dual-author event must be invalid`);
  }
});

// ---------------------------------------------------------------------------
// Error classes (AC 2)
// ---------------------------------------------------------------------------

const errorRegistry = loadJson(join(ERRORS_DIR, 'error-classes.json'));

test('error registry validates against its schema', () => {
  const validate = ajv.getSchema('https://example.com/contracts/errors/error-classes.schema.json');
  assert.ok(validate(errorRegistry), JSON.stringify(validate.errors));
});

test('exactly six error classes', () => {
  const names = errorRegistry.classes.map((c) => c.name);
  assert.equal(names.length, 6);
  assert.deepEqual([...names].sort(), [...EXPECTED_ERROR_CLASSES].sort());
});

test('error classes declare retryability and backoff', () => {
  for (const cls of errorRegistry.classes) {
    assert.equal(typeof cls.retryable, 'boolean', cls.name);
    assert.ok(cls.backoff.maxAttempts >= 1, cls.name);
    if (cls.retryable) {
      assert.ok(cls.backoff.maxAttempts > 1, `${cls.name}: retryable but maxAttempts=1`);
      assert.ok(cls.backoff.intervalSeconds > 0, cls.name);
      assert.ok(cls.backoff.backoffRate >= 1, cls.name);
    } else {
      assert.equal(cls.backoff.maxAttempts, 1, `${cls.name}: non-retryable must not retry`);
    }
  }
});

test('event errorClass enum matches the error registry', () => {
  const common = loadJson(join(EVENTS_DIR, 'common.defs.schema.json'));
  const enumNames = [...common.$defs.errorClass.enum].sort();
  const registryNames = errorRegistry.classes.map((c) => c.name).sort();
  assert.deepEqual(enumNames, registryNames);
});

test('failed NodeRunCompleted requires a structured error with a canonical class', () => {
  const validate = validators['node-run-completed'];
  const failed = clone(fixtures['node-run-completed']);
  failed.detail.status = 'failed';

  assert.ok(!validate(failed), 'failed without error must be invalid');

  failed.detail.error = {
    code: 'NodeCredentialError',
    message: 'secret medialake/nodes/foo could not be resolved',
    retryable: false,
  };
  assert.ok(validate(failed), JSON.stringify(validate.errors));

  failed.detail.error.code = 'SomeRandomError';
  assert.ok(!validate(failed), 'unknown error class must be invalid');
});

// ---------------------------------------------------------------------------
// Consumer manifest (AC 3)
// ---------------------------------------------------------------------------

test('consumer manifest registers every expected consumer with conformance commands', () => {
  const manifest = loadJson(join(CONTRACTS_DIR, 'consumers.json'));
  const ids = manifest.consumers.map((c) => c.id).sort();
  assert.deepEqual(ids, [...EXPECTED_CONSUMERS].sort());
  for (const consumer of manifest.consumers) {
    assert.ok(consumer.conformance?.command?.trim(), consumer.id);
    assert.ok(consumer.path, consumer.id);
  }
});

// ---------------------------------------------------------------------------
// Fixture hygiene
// ---------------------------------------------------------------------------

test('all fixtures carry tenant_id and an open-content probe field', () => {
  for (const [name, fixture] of Object.entries(fixtures)) {
    assert.ok(fixture.detail.tenant_id, `${name}: tenant isolation is absolute`);
    const unknown = Object.keys(fixture.detail).filter((k) => k.startsWith('x_'));
    assert.ok(unknown.length > 0, `${name}: fixture should carry an unknown field`);
  }
});

// ---------------------------------------------------------------------------
// Shared reference / extent $defs
// ---------------------------------------------------------------------------

test('ref / extent golden vectors validate; schema-expressible invalids are rejected', () => {
  const ajv = buildAjv();
  const validate = ajv.getSchema(
    'https://example.com/contracts/events/common.defs.schema.json#/$defs/ref'
  );
  assert.ok(validate, 'common.defs must export $defs/ref');
  const golden = loadJson(join(FIXTURES_DIR, 'ref-key.golden.json'));
  for (const vector of golden.valid) {
    assert.ok(validate(vector.ref), `${vector.name}: ${JSON.stringify(validate.errors)}`);
  }
  for (const vector of golden.invalid) {
    const accepted = validate(vector.ref);
    if (vector.schemaAccepts) {
      assert.ok(accepted, `${vector.name} is a typed-parser rule and must pass the schema`);
    } else {
      assert.equal(accepted, false, `${vector.name} must be rejected by the schema`);
    }
  }
});

test('subjectInput carries ref, provenance and metadata selection', () => {
  const ajv = buildAjv();
  const validate = ajv.getSchema(
    'https://example.com/contracts/events/common.defs.schema.json#/$defs/subjectInput'
  );
  assert.ok(validate(
    {
      ref: { kind: 'asset_segment', assetId: 'ast_1', extent: { kind: 'time_point', time: { value: 8, rate: 1 } } },
      provenance: [{ namespace: 'editorial.stories', version: 7, rowId: 'seg_3' }],
      metadata: { include: 'all', versions: { 'editorial.stories': 7 } },
    }
  ), JSON.stringify(validate.errors));
  assert.equal(validate({ provenance: [] }), false, 'ref is required');
});
