/**
 * CapabilityBadge — displays a model capability chip.
 */

import { Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { Capability } from '../types';

interface CapabilityBadgeProps {
  capability: Capability;
}

export function CapabilityBadge({ capability }: CapabilityBadgeProps) {
  const { t } = useI18n('workflows');

  return (
    <Chip size="sm" variant="default">
      {t(`AI_MODELS.CAPABILITIES.${capability.toUpperCase()}`)}
    </Chip>
  );
}
