/**
 * Release flag catalog (TypeScript mirror).
 *
 * `contracts/release-flags/flags.json` is the source. This file mirrors it so a flag key
 * is a type, and `__tests__/catalog.test.ts` fails when the two differ. To add a flag,
 * add it to the JSON first, then copy the entry here and into the Python mirror.
 *
 * A flag lives until its `removeBy` date, then the code that reads it is deleted along
 * with the entry (the same parity test fails once the date has passed).
 */

export interface ReleaseFlagDefinition {
  /** kebab-case, at most 64 characters. */
  readonly key: string;
  /** The value everyone gets until a platform admin stores another. */
  readonly default: boolean;
  readonly owner: string;
  /** `YYYY-MM-DD`: the day this flag must be gone. */
  readonly removeBy: string;
  readonly description: string;
}

export const RELEASE_FLAGS = [
  {
    key: 'spaces',
    default: false,
    owner: 'platform-admins',
    removeBy: '2027-03-31',
    description:
      'Shows Spaces (the launcher, the Space screens and the Spaces layout) to every user instead of the console layout.',
  },
] as const satisfies readonly ReleaseFlagDefinition[];

export type ReleaseFlagKey = (typeof RELEASE_FLAGS)[number]['key'];

/** Whether the catalog holds any flag, so whether there is anything to ask the server. */
export function hasReleaseFlags(): boolean {
  const flags: readonly ReleaseFlagDefinition[] = RELEASE_FLAGS;
  return flags.length > 0;
}

/** The catalog default of a flag. A key the catalog does not hold reads as `false`. */
export function releaseFlagDefault(key: ReleaseFlagKey): boolean {
  const flags: readonly ReleaseFlagDefinition[] = RELEASE_FLAGS;
  return flags.find((flag) => flag.key === key)?.default ?? false;
}
