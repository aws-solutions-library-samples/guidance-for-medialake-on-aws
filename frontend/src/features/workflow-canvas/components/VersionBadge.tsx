import { memo } from 'react';
import { Chip } from '@/shared/components/ui/primitives';

interface VersionBadgeProps {
  version: string;
}

export const VersionBadge = memo(({ version }: VersionBadgeProps) => {
  return (
    <Chip className="bg-wf-panel-bg text-xs font-semibold text-wf-text-secondary">{version}</Chip>
  );
});

VersionBadge.displayName = 'VersionBadge';

export default VersionBadge;
