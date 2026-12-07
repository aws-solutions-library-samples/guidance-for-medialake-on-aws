/**
 * The tools an agent version's skills request but the version does not give it.
 *
 * A skill's requested tools are a request, never a grant: a
 * skill that asks for a tool the agent lacks will tell the model it cannot use
 * it. This names those tools so whoever publishes the version can add them as
 * direct tools or assign their server.
 */
import { useQueries, useQuery } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { agentKeys, getSkill, listAllTools, skillKeys } from '../api/agentsApi';
import { missingTools } from '../skillStandard';
import type { SkillRef } from '../types';

export function SkillToolWarnings({
  skillRefs,
  directToolIds,
}: {
  skillRefs: SkillRef[];
  directToolIds: string[];
}) {
  const { t } = useI18n('agents');
  const skills = useQueries({
    queries: skillRefs.map((ref) => ({
      queryKey: skillKeys.detail(ref.skillId),
      queryFn: () => getSkill(ref.skillId),
      staleTime: 60_000,
    })),
  });
  const tools = useQuery({
    queryKey: [...agentKeys.all, 'tools', 'all'],
    queryFn: listAllTools,
    staleTime: 60_000,
  });
  const toolName = (id: string) => tools.data?.find((x) => x.id === id)?.name ?? id;
  const gaps = skills
    .map((q) => q.data)
    .filter((s): s is NonNullable<typeof s> => !!s)
    .map((s) => ({ name: s.name, missing: missingTools(s.requestedToolIds ?? [], directToolIds) }))
    .filter((g) => g.missing.length > 0);
  if (gaps.length === 0) return null;
  return (
    <ul className="mt-1 flex flex-col gap-1" aria-label={t('DETAIL.SKILL_TOOLS_LABEL')}>
      {gaps.map((g) => (
        <li key={g.name} className="text-xs text-warning">
          {t('DETAIL.SKILL_MISSING_TOOLS', {
            skill: g.name,
            tools: g.missing.map(toolName).join(', '),
          })}
        </li>
      ))}
    </ul>
  );
}
