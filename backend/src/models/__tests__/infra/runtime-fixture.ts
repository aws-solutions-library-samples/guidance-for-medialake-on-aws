/**
 * The Python-generated `models-runtime` fixture, as the TypeScript tests read it.
 *
 * `fixtures/runtime-descriptor.sample.json` is written by
 * `backend/tests/models/runtime/test_runtime_descriptor_fixture.py` from the real
 * `RuntimeTable` writers and the real `sagemaker-async` driver's `build_descriptor`, and
 * that test fails if the committed file drifts. Nothing here edits the stored shape: the
 * helpers only clone it and override fields the way a later state of the table would.
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import {
    parsePartition,
    type RuntimeModelView,
    type RuntimeTableReader,
} from '../../infra/runtime-descriptors.js';

type Item = Record<string, unknown>;

export interface RuntimeFixture {
    tableName: string;
    installationId: string;
    deploymentId: string;
    providerModelId: string;
    sourceKey: string;
    items: { source: Item; partition: Item[]; locationIndexHomeDeployments: Item[] };
    raw: { source: Item; partition: Item[]; locationIndexHomeDeployments: Item[] };
}

const PATH = fileURLToPath(new URL('../fixtures/runtime-descriptor.sample.json', import.meta.url));

/** A fresh, mutable copy of the fixture. */
export function loadFixture(): RuntimeFixture {
    return JSON.parse(readFileSync(PATH, 'utf8')) as RuntimeFixture;
}

/** A DynamoDB AttributeValue → plain value (test-only; mirrors `TypeDeserializer`). */
export function fromAttributeValue(av: Record<string, unknown>): unknown {
    const [type, value] = Object.entries(av)[0]!;
    switch (type) {
        case 'S':
            return value;
        case 'N':
            return Number(value);
        case 'BOOL':
            return value;
        case 'NULL':
            return null;
        case 'L':
            return (value as Record<string, unknown>[]).map(fromAttributeValue);
        case 'M':
            return fromItem(value as Record<string, Record<string, unknown>>);
        case 'SS':
            return value;
        case 'NS':
            return (value as string[]).map(Number);
        default:
            throw new Error(`unsupported AttributeValue type ${type}`);
    }
}

export function fromItem(raw: Record<string, unknown>): Item {
    return Object.fromEntries(
        Object.entries(raw).map(([k, v]) => [k, fromAttributeValue(v as Record<string, unknown>)]),
    );
}

/** The fixture's `deployment` item, for overriding. */
export function deploymentItem(fx: RuntimeFixture): Item {
    return fx.items.partition.find((i) => i.item_kind === 'deployment')!;
}

export function modelItem(fx: RuntimeFixture): Item {
    return fx.items.partition.find((i) => i.item_kind === 'model')!;
}

/** The parsed view of the fixture partition, after optional item overrides. */
export function fixtureView(
    edit?: (fx: RuntimeFixture) => void,
): RuntimeModelView {
    const fx = loadFixture();
    edit?.(fx);
    return parsePartition(fx.items.partition)!;
}

/**
 * {@link fixtureView} with each Deployment on its first listed instance type only.
 * The stored fixture is a pooled install (`billing.instanceTypes`), which makes a
 * processor ask SageMaker which pool served; tests that are not about pools use this.
 */
export function singleTypeFixtureView(): RuntimeModelView {
    const view = fixtureView();
    for (const d of view.deployments) {
        if (d.targetDescriptor) delete d.targetDescriptor.billing.instanceTypes;
    }
    return view;
}

export interface RecordingReader extends RuntimeTableReader {
    calls: { op: 'get' | 'query'; input: unknown }[];
}

/**
 * A {@link RuntimeTableReader} over the fixture: `GetItem` on the SOURCE key, `Query` on
 * the partition, and `Query` on `location-index`. Any other read throws, so a test also
 * proves the client never reads anything else (and never scans).
 */
export function fixtureReader(fx: RuntimeFixture = loadFixture()): RecordingReader {
    const calls: RecordingReader['calls'] = [];
    return {
        calls,
        async getItem(pk, sk) {
            calls.push({ op: 'get', input: { pk, sk } });
            const s = fx.items.source;
            return s.PK === pk && s.SK === sk ? structuredClone(s) : undefined;
        },
        async query(input) {
            calls.push({ op: 'query', input });
            if (input.indexName === 'location-index') {
                if (input.keyCondition !== 'location_id = :l AND item_kind = :k') {
                    throw new Error(`unexpected location-index condition ${input.keyCondition}`);
                }
                return fx.items.locationIndexHomeDeployments
                    .filter((r) => r.location_id === input.values[':l'] && r.item_kind === input.values[':k'])
                    .map((r) => structuredClone(r));
            }
            if (input.indexName === undefined && input.values[':pk'] === 'LOCATIONS') {
                return [];
            }
            if (input.indexName === undefined && input.keyCondition === 'PK = :pk') {
                return fx.items.partition
                    .filter((i) => i.PK === input.values[':pk'])
                    .map((i) => structuredClone(i));
            }
            throw new Error(`unexpected query ${JSON.stringify(input)}`);
        },
    };
}
