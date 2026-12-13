import type { ReactNode } from 'react';
import { MemoryPane } from '../settings/MemoryPane';

export function MemorySection({
  onStatus,
}: {
  onStatus: (msg: string, kind?: string) => void;
}): ReactNode {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <MemoryPane onStatus={onStatus} />
    </div>
  );
}
