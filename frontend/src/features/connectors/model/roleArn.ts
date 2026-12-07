/**
 * IAM role ARN display helpers.
 *
 * A full role ARN (`arn:aws:iam::123456789012:role/<prefix>-<env>-connector-a3ae69ce-role`)
 * is mostly boilerplate: the partition, service and account are identical for every
 * role in a deployment, so the only part that identifies the role is the name at the
 * end. Surfaces show the NAME as the primary value and keep the full ARN available as
 * clearly-labeled secondary detail (tooltip / secondary line), rather than making the
 * reader scan past a constant prefix.
 */

/** Matches an IAM role ARN, capturing the account and everything after `:role/`. */
const ROLE_ARN = /^arn:[^:]*:iam::(\d*):role\/(.+)$/;

export interface RoleArnParts {
  /** Friendly primary label — the role's name (last path segment). */
  name: string;
  /** The role path + name as written after `:role/` (may include a path prefix). */
  pathAndName: string;
  /** Owning account id, when the input was a parseable ARN. */
  accountId?: string;
  /** The original string, for the tooltip / secondary technical line. */
  full: string;
  /** False when the input was not a role ARN and is shown verbatim. */
  parsed: boolean;
}

/**
 * Split a role ARN into display parts. A non-ARN string (or anything unparseable)
 * is returned verbatim with `parsed: false` so callers never hide a value they
 * failed to understand.
 */
export function parseRoleArn(arn: string): RoleArnParts {
  const m = ROLE_ARN.exec(arn.trim());
  if (!m) return { name: arn, pathAndName: arn, full: arn, parsed: false };
  const [, accountId, pathAndName] = m;
  // A role ARN may carry a path (role/some/path/Name); the NAME is the last segment.
  const name = pathAndName.split('/').filter(Boolean).pop() ?? pathAndName;
  return { name, pathAndName, accountId: accountId || undefined, full: arn, parsed: true };
}

/** The friendly primary label for a role ARN (its name), or undefined when absent. */
export function roleDisplayName(arn: string | null | undefined): string | undefined {
  if (!arn) return undefined;
  return parseRoleArn(arn).name;
}
