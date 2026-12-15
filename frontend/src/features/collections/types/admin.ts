/** Orphaned collections admin wire types. */

export interface ReassignInput {
  /** A user or a team; the tenant is not a valid new owner. */
  owner: { kind: 'user' | 'team'; id: string };
}
