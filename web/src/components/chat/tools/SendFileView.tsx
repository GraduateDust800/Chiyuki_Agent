import { useMemo, type ReactNode } from 'react';
import { attachmentsFromPayload } from '../../../lib/attachments';
import { SentAttachments } from '../SentAttachments';
import type { ToolViewProps } from './shared';

/** `send_file` result: the files already appear at the end of the bubble, so
 *  this body is just the expanded metadata view. */
export function SendFileView({ data }: ToolViewProps): ReactNode {
  const attachments = useMemo(() => attachmentsFromPayload(data), [data]);
  if (!attachments.length) return null;
  return <SentAttachments attachments={attachments} />;
}
