import type { ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { isRecord, numOf, Pill, text, type ToolViewProps } from './shared';

function argOf(tool: ToolViewProps['tool'], ...keys: string[]): string {
  const args = tool.args;
  if (!isRecord(args)) return '';
  for (const key of keys) {
    const value = text(args[key]);
    if (value) return value;
  }
  return '';
}

export function TerminalView({ data, tool }: ToolViewProps): ReactNode {
  if (!isRecord(data)) return null;
  const stdout = text(data.stdout).trimEnd();
  const stderr = text(data.stderr).trimEnd();
  const code = numOf(data.return_code);
  const command = argOf(tool, 'command', 'code', 'package_name');
  const isPython = tool.name === 'execute_python_code';
  const ok = code == null || code === 0;

  if (!stdout && !stderr && code == null) return null;

  return (
    <div className="flex flex-col gap-2">
      {command && (
        <div className="overflow-hidden rounded-lg border border-separator/60 bg-default/60">
          <div className="flex items-center justify-between border-b border-separator/50 px-2 py-1">
            <span className="font-mono text-[10px] uppercase tracking-wide text-muted">
              {isPython ? 'python' : tool.name === 'pip_install' ? 'pip' : 'shell'}
            </span>
            <Pill tone={ok ? 'success' : 'danger'}>
              {t('terminal_exit', 'exit {code}').replace('{code}', code == null ? '?' : String(code))}
            </Pill>
          </div>
          <pre className="max-h-40 overflow-auto px-2.5 py-2 font-mono text-[11px] leading-[1.6] text-foreground/80 whitespace-pre-wrap break-words">
            {isPython ? command : `$ ${command}`}
          </pre>
        </div>
      )}

      <div className="overflow-hidden rounded-lg border border-separator/60 bg-[#0f1319]">
        {stdout && (
          <pre className="max-h-72 overflow-auto px-2.5 py-2 font-mono text-[11px] leading-[1.6] text-[#d7dde7] whitespace-pre-wrap break-words">
            {stdout}
          </pre>
        )}
        {stderr && (
          <pre
            className={`max-h-56 overflow-auto px-2.5 py-2 font-mono text-[11px] leading-[1.6] whitespace-pre-wrap break-words ${
              stdout ? 'border-t border-white/5' : ''
            } text-[#ff9b9b]`}
          >
            {stderr}
          </pre>
        )}
        {!stdout && !stderr && (
          <div className="px-2.5 py-2 text-[11px] text-white/40">
            {t('terminal_no_output', '（无输出）')}
          </div>
        )}
      </div>
    </div>
  );
}
