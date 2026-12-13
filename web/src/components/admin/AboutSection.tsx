import { useEffect, useState, type ReactNode } from 'react';
import { t } from '../../lib/i18n';
import { Card } from './ui';
import type { AdminOverview } from '../../types';

export function AboutSection(): ReactNode {
  const [app, setApp] = useState<AdminOverview['app'] | null>(null);

  useEffect(() => {
    fetch('/api/admin/overview')
      .then((r) => r.json())
      .then((d) => {
        if (d.success) setApp(d.app);
      })
      .catch(() => undefined);
  }, []);

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-4 p-3 sm:p-5">
      <Card>
        <div className="flex items-center gap-3">
          <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-gradient-to-br from-accent to-accent/70 text-xl text-accent-foreground shadow-lg shadow-accent/30">
            ◆
          </span>
          <div>
            <div className="text-lg font-semibold">Chiyuki Agent</div>
            <div className="text-xs text-muted">
              {t('admin_about_tagline', '带推理摘要与可扩展插件系统的本地 AI 智能体')}
            </div>
          </div>
          <span className="ml-auto rounded-full bg-default px-3 py-1 text-xs text-muted">
            v{app?.version || '—'}
          </span>
        </div>
      </Card>

      <Card title={t('admin_overview_system', '系统信息')}>
        <dl className="flex flex-col gap-2 text-sm">
          {[
            [t('admin_info_version', '版本'), app?.version],
            [t('admin_info_python', 'Python'), app?.python],
            [t('admin_info_platform', '系统'), app?.platform],
            [t('admin_info_language', '语言'), app?.language],
            [t('admin_info_root', '项目根目录'), app?.project_root],
            [t('admin_info_config', '配置文件'), app?.config_path],
          ].map(([label, value]) => (
            <div key={label} className="flex items-start gap-3">
              <dt className="w-24 shrink-0 text-xs text-muted">{label}</dt>
              <dd className="min-w-0 flex-1 break-all font-mono text-[13px]">{value || '—'}</dd>
            </div>
          ))}
        </dl>
      </Card>

      <Card title={t('admin_about_links', '相关文档')}>
        <ul className="flex flex-col gap-1.5 text-sm">
          <li>
            <a className="text-accent hover:underline" href="/" target="_blank" rel="noreferrer">
              {t('admin_about_chat', '返回聊天界面')}
            </a>
          </li>
          <li className="text-muted">{t('admin_about_docs_hint', '插件开发指南见项目内 docs/plugin-development.md')}</li>
        </ul>
      </Card>
    </div>
  );
}
