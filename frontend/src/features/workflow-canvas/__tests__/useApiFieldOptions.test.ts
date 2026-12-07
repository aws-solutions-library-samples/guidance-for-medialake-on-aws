/**
 * The `api:` options-source hints: `{sibling}` placeholders, `fields=` and `sets=`.
 *
 * Connector settings are the first declarations that need them — an option listed for
 * the chosen integration fills its endpoint; an S3 bucket fills its region and account
 * — but nothing here is connector-specific: a node manifest declares the same hints
 * the same way.
 */

import { describe, expect, it } from 'vitest';
import {
  optionsSourcePlaceholders,
  parseApiOptionsSource,
  parseSiblingSetters,
  resolveOptionsSource,
  siblingValuesFromPick,
} from '../components/fields/useApiFieldOptions';

const REMOTE_OPTIONS =
  'api:/integrations/options?integrationId={integrationId}&fields=id,label&sets=endpoint:endpoint';
const S3_BUCKETS =
  'api:/connectors/available-buckets?fields=name,name&sets=bucketRegion:region,bucketAccountId:accountId';

describe('{sibling} placeholders', () => {
  it('names the siblings a source carries', () => {
    expect(optionsSourcePlaceholders(REMOTE_OPTIONS)).toEqual(['integrationId']);
    expect(optionsSourcePlaceholders(S3_BUCKETS)).toEqual([]);
    expect(optionsSourcePlaceholders('api:/a/{x}/b?y={y}&z={x}')).toEqual(['x', 'y']);
  });

  it('substitutes the sibling value, URL-encoded', () => {
    expect(resolveOptionsSource(REMOTE_OPTIONS, { integrationId: 'int/1&x y' })).toEqual({
      source:
        'api:/integrations/options?integrationId=int%2F1%26x%20y&fields=id,label&sets=endpoint:endpoint',
      waitingFor: [],
    });
    expect(resolveOptionsSource('api:/stores/{storeId}/items', { storeId: 's 1' }).source).toBe(
      'api:/stores/s%201/items'
    );
  });

  it('waits while a carried sibling is empty, and is not requestable', () => {
    for (const empty of [undefined, null, '', []]) {
      expect(resolveOptionsSource(REMOTE_OPTIONS, { integrationId: empty })).toEqual({
        source: null,
        waitingFor: ['integrationId'],
      });
    }
    expect(resolveOptionsSource(REMOTE_OPTIONS)).toEqual({
      source: null,
      waitingFor: ['integrationId'],
    });
  });

  it('leaves a source without placeholders as it is', () => {
    expect(resolveOptionsSource(S3_BUCKETS, {})).toEqual({ source: S3_BUCKETS, waitingFor: [] });
  });
});

describe('request path', () => {
  it('keeps the endpoint parameters and leaves the form-only hints out', () => {
    const resolved = resolveOptionsSource(REMOTE_OPTIONS, { integrationId: 'int-1' }).source!;
    expect(parseApiOptionsSource(resolved)).toEqual({
      path: 'integrations/options?integrationId=int-1&pageSize=100',
      valueKey: 'id',
      labelKey: 'label',
    });
  });

  it('reads value and label keys from `fields`, snake_case mapped to camelCase', () => {
    expect(parseApiOptionsSource('api:/pipelines?fields=pipeline_id,display_name')).toEqual({
      path: 'pipelines?pageSize=100',
      valueKey: 'pipelineId',
      labelKey: 'displayName',
    });
    expect(parseApiOptionsSource(S3_BUCKETS)).toEqual({
      path: 'connectors/available-buckets?pageSize=100',
      valueKey: 'name',
      labelKey: 'name',
    });
  });

  it('keeps a page size the source already set', () => {
    expect(parseApiOptionsSource('api:/connectors?pageSize=5').path).toBe('connectors?pageSize=5');
  });
});

describe('sets= hint', () => {
  it('reads every target:key pair', () => {
    expect(parseSiblingSetters(REMOTE_OPTIONS)).toEqual([{ target: 'endpoint', key: 'endpoint' }]);
    expect(parseSiblingSetters(S3_BUCKETS)).toEqual([
      { target: 'bucketRegion', key: 'region' },
      { target: 'bucketAccountId', key: 'accountId' },
    ]);
    expect(parseSiblingSetters('api:/connectors?fields=id,name')).toEqual([]);
  });

  it("fills each target from the picked item's key", () => {
    expect(
      siblingValuesFromPick(parseSiblingSetters(S3_BUCKETS), {
        name: 'media-bucket',
        region: 'eu-west-1',
        accountId: '123456789012',
      })
    ).toEqual({ bucketRegion: 'eu-west-1', bucketAccountId: '123456789012' });
  });

  it('clears a target the item does not carry (null or absent)', () => {
    const values = siblingValuesFromPick(parseSiblingSetters(S3_BUCKETS), {
      name: 'media-bucket',
      region: null,
    });
    expect(Object.values(values).every((value) => value === undefined)).toBe(true);
    expect(Object.keys(values).length).toBeGreaterThan(0);
    expect(siblingValuesFromPick(parseSiblingSetters(REMOTE_OPTIONS), undefined)).toEqual({});
  });
});
