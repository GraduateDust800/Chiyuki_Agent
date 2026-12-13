import { useMemo, type ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { attachmentsFromPayload } from '../../../lib/attachments';
import { SentAttachments } from '../SentAttachments';
import type { ToolViewProps } from './shared';

/**
 * Result of any tool that ran on a remote plugin host and produced files.
 *
 * The backend downloads those files and answers with
 * ``{remote_artifacts: true, host, files: [...]}``; the files are already
 * attached to the end of the bubble, so this is just the metadata view plus
 * the host name that produced them.
 */
export function RemoteFilesView({ data }: ToolViewProps): ReactNode {
  const attachments = useMemo(() => attachmentsFromPayload(data), [data]);
  if (!attachments.length) return null;
  const host = data && typeof data === 'object' && !Array.isArray(data)
    ? String((data as Record<string, unknown>).host || '')
    : '';
  return (
    <div className="flex flex-col gap-1.5">
      {host && (
        <div className="text-[11px] text-muted">
          {t('tool_view_remote_files_host', '来自远程宿主')}: <span className="font-mono">{host}</span>
        </div>
      )}
      <SentAttachments attachments={attachments} />
    </div>
  );
}
