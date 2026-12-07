/**
 * Labels for the runtime's skill tools in the chat's steps.
 *
 * The interface agent loads a skill with the local `skills` tool and reads its
 * reference files with `read_skill_reference`.
 * Those calls are steps like any other, but "Skills" with raw arguments does not
 * say what happened; these labels name the skill (and the file).
 */
type Translate = (key: string, options?: Record<string, unknown>) => string;

export function skillStepLabel(
  toolName: string | undefined | null,
  args: Record<string, unknown> | undefined | null,
  t: Translate
): string | null {
  const name = typeof args?.skill_name === 'string' ? args.skill_name : '';
  if (!name) return null;
  if (toolName === 'skills') {
    return t('chat:TOOLS.SKILL_LOADED', { name, defaultValue: 'Used the {{name}} skill' });
  }
  if (toolName === 'read_skill_reference' && typeof args?.path === 'string') {
    return t('chat:TOOLS.SKILL_REFERENCE_READ', {
      path: args.path,
      name,
      defaultValue: 'Read {{path}} from the {{name}} skill',
    });
  }
  return null;
}
