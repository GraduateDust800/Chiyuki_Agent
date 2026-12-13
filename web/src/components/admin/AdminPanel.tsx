import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useApp } from '../../store/AppContext';
import { MobileDrawer } from '../layout/MobileDrawer';
import { useIsMobile } from '../../lib/responsive';
import { t } from '../../lib/i18n';
import { OverviewSection } from './OverviewSection';
import { SessionsSection } from './SessionsSection';
import { WorkspacesSection } from './WorkspacesSection';
import { PluginsSection } from './PluginsSection';
import { ConfigsSection } from './ConfigsSection';
import { ModelsSection } from './ModelsSection';
import { ModelPresetsSection } from './ModelPresetsSection';
import { PersonasSection } from './PersonasSection';
import { ProfilesSection } from './ProfilesSection';
import { ModesSection } from './ModesSection';
import { MemorySection } from './MemorySection';
import { RemoteHostsSection } from './RemoteHostsSection';
import { SystemSection } from './SystemSection';
import { AboutSection } from './AboutSection';
import { AccountsSection } from './AccountsSection';

type SectionId =
  | 'overview'
  | 'sessions'
  | 'workspaces'
  | 'plugins'
  | 'remote'
  | 'models'
  | 'model-presets'
  | 'personas'
  | 'profiles'
  | 'modes'
  | 'configs'
  | 'memory'
  | 'accounts'
  | 'system'
  | 'about';

interface NavItem {
  id: SectionId;
  labelKey: string;
  label: string;
  descKey: string;
  desc: string;
}

const NAV: { group: string; groupKey: string; items: NavItem[] }[] = [
  {
    group: '概览',
    groupKey: 'admin_nav_group_overview',
    items: [
      { id: 'overview', labelKey: 'admin_nav_overview', label: '仪表盘', descKey: 'admin_nav_overview_desc', desc: '系统状态与统计' },
    ],
  },
  {
    group: '管理',
    groupKey: 'admin_nav_group_manage',
    items: [
      { id: 'sessions', labelKey: 'admin_nav_sessions', label: '会话管理', descKey: 'admin_nav_sessions_desc', desc: '查看、重命名、清空与删除会话' },
      { id: 'workspaces', labelKey: 'admin_nav_workspaces', label: '工作区管理', descKey: 'admin_nav_workspaces_desc', desc: '管理会话所属目录' },
      { id: 'plugins', labelKey: 'admin_nav_plugins', label: '插件管理', descKey: 'admin_nav_plugins_desc', desc: '启用 / 禁用 / 重载插件' },
      { id: 'remote', labelKey: 'admin_nav_remote', label: '远程插件', descKey: 'admin_nav_remote_desc', desc: '跨设备插件宿主的连接状态' },
      { id: 'models', labelKey: 'admin_nav_models', label: '模型设置', descKey: 'admin_nav_models_desc', desc: '主模型 / 摘要 / 视觉 提供方' },
      { id: 'model-presets', labelKey: 'admin_nav_model_presets', label: '模型切换', descKey: 'admin_nav_model_presets_desc', desc: '在已配置的模型 / 供应商之间切换' },
      { id: 'personas', labelKey: 'admin_nav_personas', label: '人格管理', descKey: 'admin_nav_personas_desc', desc: '多人格与角色设定' },
      { id: 'profiles', labelKey: 'admin_nav_profiles', label: '配置档案', descKey: 'admin_nav_profiles_desc', desc: '每个群 / 会话独立配置人格、插件与工具' },
      { id: 'modes', labelKey: 'admin_nav_modes', label: '模式管理', descKey: 'admin_nav_modes_desc', desc: 'Build / Plan 与插件自定义模式' },
      { id: 'configs', labelKey: 'admin_nav_configs', label: '配置编辑', descKey: 'admin_nav_configs_desc', desc: '全局与插件配置文件' },
      { id: 'memory', labelKey: 'admin_nav_memory', label: '记忆管理', descKey: 'admin_nav_memory_desc', desc: '原子记忆与永久记忆' },
      { id: 'accounts', labelKey: 'admin_nav_accounts', label: '账号管理', descKey: 'admin_nav_accounts_desc', desc: '登录账号、角色与注册策略' },
    ],
  },
  {
    group: '其他',
    groupKey: 'admin_nav_group_other',
    items: [
      { id: 'system', labelKey: 'admin_nav_system', label: '系统控制', descKey: 'admin_nav_system_desc', desc: '重启 / 停止程序与运行日志' },
      { id: 'about', labelKey: 'admin_nav_about', label: '关于', descKey: 'admin_nav_about_desc', desc: '版本与运行环境' },
    ],
  },
];

export function AdminPanel({ onClose }: { onClose: () => void }): ReactNode {
  const { connected } = useApp();
  const [section, setSection] = useState<SectionId>('overview');
  const [status, setStatus] = useState<{ msg: string; kind?: string }>({ msg: '' });
  // Below ``md`` (and on landscape phones) the nav lives in a drawer instead of
  // the docked column.
  const isMobile = useIsMobile();
  const [navOpen, setNavOpen] = useState(false);

  useEffect(() => {
    if (!isMobile) setNavOpen(false);
  }, [isMobile]);

  const onStatus = useCallback((msg: string, kind?: string) => {
    setStatus((prev) => (prev.msg === msg && prev.kind === kind ? prev : { msg, kind }));
  }, []);

  const selectSection = useCallback((id: SectionId) => {
    setSection(id);
    setStatus({ msg: '' });
    setNavOpen(false);
  }, []);

  const allItems = NAV.flatMap((g) => g.items);
  const current = allItems.find((i) => i.id === section) || allItems[0];

  const renderSection = () => {
    switch (section) {
      case 'overview':
        return <OverviewSection onStatus={onStatus} />;
      case 'sessions':
        return <SessionsSection onStatus={onStatus} onOpenSession={() => onClose()} />;
      case 'workspaces':
        return <WorkspacesSection onStatus={onStatus} onOpenWorkspace={() => onClose()} />;
      case 'plugins':
        return <PluginsSection onStatus={onStatus} />;
      case 'remote':
        return <RemoteHostsSection onStatus={onStatus} />;
      case 'models':
        return <ModelsSection onStatus={onStatus} />;
      case 'model-presets':
        return <ModelPresetsSection onStatus={onStatus} />;
      case 'personas':
        return <PersonasSection onStatus={onStatus} />;
      case 'profiles':
        return <ProfilesSection onStatus={onStatus} />;
      case 'modes':
        return <ModesSection onStatus={onStatus} />;
      case 'configs':
        return <ConfigsSection onStatus={onStatus} />;
      case 'memory':
        return <MemorySection onStatus={onStatus} />;
      case 'accounts':
        return <AccountsSection onStatus={onStatus} />;
      case 'system':
        return <SystemSection onStatus={onStatus} />;
      case 'about':
        return <AboutSection />;
      default:
        return null;
    }
  };

  return (
    <div className="flex h-full w-full overflow-hidden text-foreground">
      {/* Decided in JS rather than with ``md:flex``: a rotated phone is past
          ``md`` but must still use the drawer, and CSS alone cannot know that. */}
      {!isMobile && (
        <aside className="flex h-full w-60 shrink-0 flex-col border-r border-separator bg-surface/80 backdrop-blur-xl">
          <AdminNav section={section} connected={connected} onSelect={selectSection} onBack={onClose} />
        </aside>
      )}

      <MobileDrawer open={navOpen} onClose={() => setNavOpen(false)} label={t('admin_title', '管理面板')}>
        <div className="flex h-full w-[280px] max-w-[86vw] flex-col bg-surface">
          <AdminNav
            section={section}
            connected={connected}
            onSelect={selectSection}
            onBack={() => {
              setNavOpen(false);
              onClose();
            }}
          />
        </div>
      </MobileDrawer>

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-2 border-b border-separator/70 bg-surface/70 px-3 py-2.5 backdrop-blur-xl sm:gap-3 sm:px-5 sm:py-3">
          <button
            type="button"
            className={`icon-btn flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-muted transition hover:bg-surface-hover hover:text-foreground active:scale-95 ${
              isMobile ? '' : 'md:hidden'
            }`}
            title={t('admin_title', '管理面板')}
            aria-label={t('admin_title', '管理面板')}
            onClick={() => setNavOpen(true)}
          >
            <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <line x1="3" y1="6" x2="21" y2="6" />
              <line x1="3" y1="12" x2="21" y2="12" />
              <line x1="3" y1="18" x2="21" y2="18" />
            </svg>
          </button>
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-sm font-semibold">{t(current.labelKey, current.label)}</h2>
            <p className="truncate text-[11px] text-muted">{t(current.descKey, current.desc)}</p>
          </div>
          {status.msg && (
            <span
              className={`max-w-[40%] truncate text-xs ${
                status.kind === 'err' ? 'text-danger' : status.kind === 'ok' ? 'text-success' : 'text-muted'
              }`}
              title={status.msg}
            >
              {status.msg}
            </span>
          )}
        </header>

        <div className="min-h-0 flex-1 overflow-auto">{renderSection()}</div>
      </main>
    </div>
  );
}

function AdminNav({
  section,
  connected,
  onSelect,
  onBack,
}: {
  section: SectionId;
  connected: boolean;
  onSelect: (id: SectionId) => void;
  onBack: () => void;
}): ReactNode {
  return (
    <>
      <div className="flex items-center gap-2.5 px-4 py-4">
        <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-accent to-accent/70 text-sm text-accent-foreground shadow-lg shadow-accent/30">
          ◆
        </span>
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold">{t('admin_title', '管理面板')}</div>
          <div className="truncate text-[11px] text-muted">Chiyuki Agent</div>
        </div>
      </div>

      <button
        type="button"
        className="mx-3 mb-2 flex items-center justify-center gap-2 rounded-xl border border-border px-3 py-2 text-xs text-muted transition hover:border-accent/50 hover:bg-accent-soft hover:text-accent-soft-foreground"
        onClick={onBack}
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <line x1="19" y1="12" x2="5" y2="12" />
          <polyline points="12 19 5 12 12 5" />
        </svg>
        {t('admin_back_to_chat', '返回聊天')}
      </button>

      <nav className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        {NAV.map((group) => (
          <div key={group.groupKey} className="mb-2">
            <div className="px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted">
              {t(group.groupKey, group.group)}
            </div>
            {group.items.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`mb-0.5 flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-sm transition-all ${
                  section === item.id
                    ? 'bg-accent-soft text-accent-soft-foreground shadow-sm shadow-accent/10'
                    : 'text-muted hover:bg-surface-hover hover:text-foreground'
                }`}
                onClick={() => onSelect(item.id as SectionId)}
              >
                <NavIcon name={item.id} active={section === item.id} />
                <span className="truncate">{t(item.labelKey, item.label)}</span>
              </button>
            ))}
          </div>
        ))}
      </nav>

      <div className="flex items-center gap-2 border-t border-separator px-4 py-2.5 text-[11px] text-muted">
        <span className={`h-2 w-2 rounded-full ${connected ? 'bg-success' : 'bg-danger'}`} />
        {connected ? t('admin_connected', '已连接') : t('admin_disconnected', '未连接')}
      </div>
    </>
  );
}

function NavIcon({ name, active }: { name: SectionId; active: boolean }): ReactNode {
  const common = {
    width: 16,
    height: 16,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    className: active ? 'text-accent' : '',
  } as const;

  switch (name) {
    case 'overview':
      return (
        <svg {...common}>
          <rect x="3" y="3" width="7" height="7" rx="1.5" />
          <rect x="14" y="3" width="7" height="7" rx="1.5" />
          <rect x="3" y="14" width="7" height="7" rx="1.5" />
          <rect x="14" y="14" width="7" height="7" rx="1.5" />
        </svg>
      );
    case 'sessions':
      return (
        <svg {...common}>
          <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z" />
        </svg>
      );
    case 'workspaces':
      return (
        <svg {...common}>
          <path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" />
        </svg>
      );
    case 'plugins':
      return (
        <svg {...common}>
          <path d="M20.24 12.24a6 6 0 00-8.49-8.49L5 10.5V19h8.5z" />
          <line x1="16" y1="8" x2="2" y2="22" />
        </svg>
      );
    case 'remote':
      return (
        <svg {...common}>
          <rect x="3" y="4" width="18" height="6" rx="1.5" />
          <rect x="3" y="14" width="18" height="6" rx="1.5" />
          <line x1="7" y1="7" x2="7" y2="7" />
          <line x1="7" y1="17" x2="7" y2="17" />
        </svg>
      );
    case 'models':
      return (
        <svg {...common}>
          <rect x="4" y="4" width="16" height="16" rx="2" />
          <rect x="9" y="9" width="6" height="6" />
          <line x1="9" y1="1" x2="9" y2="4" />
          <line x1="15" y1="1" x2="15" y2="4" />
          <line x1="9" y1="20" x2="9" y2="23" />
          <line x1="15" y1="20" x2="15" y2="23" />
        </svg>
      );
    case 'model-presets':
      return (
        <svg {...common}>
          <polyline points="17 1 21 5 17 9" />
          <path d="M3 11V9a4 4 0 014-4h14" />
          <polyline points="7 23 3 19 7 15" />
          <path d="M21 13v2a4 4 0 01-4 4H3" />
        </svg>
      );
    case 'personas':
      return (
        <svg {...common}>
          <circle cx="12" cy="8" r="4" />
          <path d="M4 21a8 8 0 0116 0" />
        </svg>
      );
    case 'profiles':
      return (
        <svg {...common}>
          <path d="M12 2l9 5-9 5-9-5z" />
          <path d="M3 12l9 5 9-5" />
          <path d="M3 17l9 5 9-5" />
        </svg>
      );
    case 'modes':
      return (
        <svg {...common}>
          <line x1="4" y1="6" x2="20" y2="6" />
          <line x1="4" y1="12" x2="20" y2="12" />
          <line x1="4" y1="18" x2="20" y2="18" />
          <circle cx="9" cy="6" r="2" fill="currentColor" stroke="none" />
          <circle cx="15" cy="12" r="2" fill="currentColor" stroke="none" />
          <circle cx="8" cy="18" r="2" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'configs':
      return (
        <svg {...common}>
          <path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z" />
          <polyline points="14 2 14 8 20 8" />
          <line x1="8" y1="13" x2="16" y2="13" />
          <line x1="8" y1="17" x2="13" y2="17" />
        </svg>
      );
    case 'memory':
      return (
        <svg {...common}>
          <path d="M12 2a7 7 0 00-7 7c0 3 2 5 3 6v3h8v-3c1-1 3-3 3-6a7 7 0 00-7-7z" />
          <line x1="9" y1="21" x2="15" y2="21" />
        </svg>
      );
    case 'accounts':
      return (
        <svg {...common}>
          <path d="M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2" />
          <circle cx="9" cy="7" r="4" />
          <path d="M23 21v-2a4 4 0 00-3-3.87" />
          <path d="M16 3.13a4 4 0 010 7.75" />
        </svg>
      );
    case 'about':
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="9" />
          <line x1="12" y1="11" x2="12" y2="16" />
          <line x1="12" y1="8" x2="12" y2="8" />
        </svg>
      );
    case 'system':
      return (
        <svg {...common}>
          <path d="M18.36 6.64a9 9 0 11-12.73 0" />
          <line x1="12" y1="2" x2="12" y2="12" />
        </svg>
      );
    default:
      return null;
  }
}
