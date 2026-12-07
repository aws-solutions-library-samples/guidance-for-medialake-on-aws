import { describe, expect, it } from 'vitest';

import { managedIntakeRootId, uuidV5 } from '../domain/intake-root.js';

describe('managedIntakeRootId', () => {
    it("matches the connectors domain's managed_connector_id (Python uuid.uuid5)", () => {
        // uuid.uuid5(uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8"),
        //   "medialake:connector:default:<prefix>-<env>-uploads-123456789012-us-east-1")
        expect(managedIntakeRootId('default', 'ml-dev-uploads-123456789012-us-east-1')).toBe(
            'c5ca63a5-02d6-5db7-8cc7-23d8a425fbca',
        );
    });

    it('is a version 5, RFC 4122 variant UUID that depends on tenant and bucket', () => {
        const id = managedIntakeRootId('t1', 'bucket');
        expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
        expect(managedIntakeRootId('t2', 'bucket')).not.toBe(id);
        expect(managedIntakeRootId('t1', 'other')).not.toBe(id);
    });

    it('matches the RFC 4122 appendix example', () => {
        // uuid5(NAMESPACE_DNS, "www.example.com")
        expect(uuidV5('6ba7b810-9dad-11d1-80b4-00c04fd430c8', 'www.example.com')).toBe(
            '2ed6657d-e927-568b-95e1-2665a8aea6a2',
        );
    });
});
