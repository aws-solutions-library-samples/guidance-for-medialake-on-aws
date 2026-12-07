/**
 * One rule for initials in names: `J.D.` and `JD` are the same token.
 *
 * Mirrors the backend rule used by the search analyzers and identity resolution
 * (`shared_utilities.name_normalization`). The pattern is the SAME regular expression the
 * OpenSearch char filter runs — JavaScript supports the variable-length lookbehind it needs —
 * and one table of cases (`backend/tests/shared_utilities/initials_normalization_cases.json`) is
 * asserted against every implementation.
 */
const INITIALS =
  /(?<=(?:^|[^\p{L}\p{N}.])(?:\p{L}\.){0,8}\p{L})\.(?=\p{L}\.)|(?<=(?:^|[^\p{L}\p{N}.])(?:\p{L}\.){1,8}\p{L})\./gu;

/** `text` with the periods of every initials run removed (`R.T. Kessler` → `RT Kessler`). */
export function normalizeInitials(text: string): string {
  return text.includes('.') ? text.replace(INITIALS, '') : text;
}

/** The comparison key for a name: initials normalized, trimmed, case-folded. */
export function nameKey(name: string): string {
  return normalizeInitials(name).trim().toLowerCase();
}

/**
 * A name fragment as the entity lookup should receive it while it is being typed.
 *
 * `normalizeInitials` only drops the periods of a FINISHED initials run (`J.D.`), because a
 * single trailing period is ambiguous in prose. Mid-typing, `J.D` is unambiguous — a run of
 * single letters joined by periods — and is indexed as `JD`, so the periods go here too.
 */
export function typeaheadName(fragment: string): string {
  return normalizeInitials(fragment).replace(
    /(^|[^\p{L}\p{N}.])((?:\p{L}\.)+\p{L})\.?(?=$|[^\p{L}\p{N}])/gu,
    (_m, lead: string, run: string) => `${lead}${run.replace(/\./g, '')}`
  );
}
