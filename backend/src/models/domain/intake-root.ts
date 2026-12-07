/**
 * The storage root of the managed intake bucket, where saved generated media lands.
 *
 * The asset service addresses an object by storage root and key (`{rootId, key}`).
 * The intake bucket is watched by the managed intake connector, whose id IS the root
 * id: a UUIDv5 of the tenant and bucket, derived the same way by the connectors domain
 * (`connectors/api/managed_intake.py` `managed_connector_id`) and the uploads alias
 * seed. A caller that needs to look up what it saved (`GET /assets/by-location`)
 * uses this id with the key it wrote.
 */

import { createHash } from 'node:crypto';

/** `connectors/api/managed_intake.py` `_ID_NAMESPACE` (the RFC 4122 DNS namespace). */
const ID_NAMESPACE = '6ba7b810-9dad-11d1-80b4-00c04fd430c8';

/** RFC 4122 version-5 UUID of `name` in `namespace`. */
export function uuidV5(namespace: string, name: string): string {
    const ns = Buffer.from(namespace.replace(/-/g, ''), 'hex');
    if (ns.length !== 16) throw new Error(`invalid UUID namespace: ${namespace}`);
    const bytes = createHash('sha1')
        .update(Buffer.concat([ns, Buffer.from(name, 'utf8')]))
        .digest()
        .subarray(0, 16);
    bytes[6] = (bytes[6] & 0x0f) | 0x50;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = bytes.toString('hex');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** The managed intake connector's id (its storage root id) for a tenant and bucket. */
export function managedIntakeRootId(tenantId: string, bucket: string): string {
    return uuidV5(ID_NAMESPACE, `medialake:connector:${tenantId}:${bucket}`);
}
