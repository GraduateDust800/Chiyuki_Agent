import type { ReactNode } from 'react';
import type { AttachmentRecord } from '../../types';
import { FileCard } from './FileCard';

/**
 * Files the assistant actually sent during this turn, appended to the end of
 * its bubble. Images get an inline preview; everything else uses the same
 * card as user uploads.
 */
export function SentAttachments({ attachments }: { attachments: AttachmentRecord[] }): ReactNode {
  if (!attachments.length) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-2">
      {attachments.map((att, index) => {
        const key = `${att.url || att.name}-${index}`;
        if (att.kind === 'image' && att.url) {
          return (
            <a
              key={key}
              href={att.url}
              target="_blank"
              rel="noreferrer"
              download={att.name}
              title={att.name}
              className="group block overflow-hidden rounded-xl border border-separator/60 bg-default"
            >
              <img
                src={att.url}
                alt={att.name}
                loading="lazy"
                className="max-h-56 w-auto max-w-full object-contain transition duration-200 group-hover:scale-[1.01]"
              />
            </a>
          );
        }
        return <FileCard key={key} att={att} />;
      })}
    </div>
  );
}
