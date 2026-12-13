import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useApp } from './store/AppContext';
import { useAuth } from './store/AuthContext';
import { Sidebar } from './components/layout/Sidebar';
import { ChatHeader } from './components/layout/ChatHeader';
import { ChatView } from './components/chat/ChatView';
import { TodoProgressBar } from './components/chat/TodoProgressBar';
import { Composer } from './components/chat/Composer';
import { ThinkingPanel } from './components/chat/ThinkingPanel';
import { WorkspacePickerModal } from './components/dialogs/WorkspacePickerModal';
import { RenameWorkspaceModal } from './components/dialogs/RenameWorkspaceModal';
import { DeleteWorkspaceModal } from './components/dialogs/DeleteWorkspaceModal';
import { AdminPanel } from './components/admin/AdminPanel';
import { ServerOverlay } from './components/ServerOverlay';
import { MobileDrawer } from './components/layout/MobileDrawer';
import { ToastHost } from './components/ToastHost';
import { ConfirmHost } from './components/ConfirmHost';
import { getThemeMode, resolveTheme, applyTheme } from './lib/theme';
import { useIsMobile } from './lib/responsive';
import { installViewportHeight } from './lib/viewport';
import { t } from './lib/i18n';
import type { WorkspaceSummary } from './types';

export function App(): ReactNode {
  const { panelOpen, closePanel, currentSessionId, messages } = useApp();
  const { isAdmin } = useAuth();
  const [view, setView] = useState<'chat' | 'admin'>('chat');
  const [selectionMode, setSelectionMode] = useState(false);
  const isMobile = useIsMobile();
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [picker, setPicker] = useState<{ open: boolean; workspaceId: string | null }>({
    open: false,
    workspaceId: null,
  });
  const [renameWs, setRenameWs] = useState<WorkspaceSummary | null>(null);
  const [removeWs, setRemoveWs] = useState<WorkspaceSummary | null>(null);

  const canSelect = messages.some((msg) => msg.kind === 'user' || msg.kind === 'assistant');
  const exitSelection = useCallback(() => setSelectionMode(false), []);
  const toggleSelection = useCallback(() => setSelectionMode((value) => !value), []);

  // A session switch or an empty chat must never leave the toolbar stranded.
  useEffect(() => {
    setSelectionMode(false);
  }, [currentSessionId]);

  useEffect(() => {
    if (!canSelect) setSelectionMode(false);
  }, [canSelect]);

  // Track the visual viewport so the composer stays above the soft keyboard.
  useEffect(() => installViewportHeight(), []);

  // A phone never shows the docked sidebar, so drop the drawer when the window
  // grows past the breakpoint (and vice versa) instead of leaving it off-screen.
  useEffect(() => {
    if (!isMobile) setMobileSidebarOpen(false);
  }, [isMobile]);

  useEffect(() => {
    applyTheme(getThemeMode());
    const media = window.matchMedia('(prefers-color-scheme: light)');
    const onChange = () => {
      if (getThemeMode() === 'system') {
        applyTheme(resolveTheme('system') as unknown as ReturnType<typeof getThemeMode>);
      }
    };
    if (media.addEventListener) media.addEventListener('change', onChange);
    return () => {
      if (media.removeEventListener) media.removeEventListener('change', onChange);
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        closePanel();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [closePanel]);

  const openPicker = () => setPicker({ open: true, workspaceId: null });
  const closeMobileSidebar = () => setMobileSidebarOpen(false);

  const sidebar = (
    <Sidebar
      onAddWorkspace={openPicker}
      onRenameWorkspace={setRenameWs}
      onRemoveWorkspace={setRemoveWs}
      onRelocateWorkspace={(ws) => setPicker({ open: true, workspaceId: ws.id })}
      onNavigate={isMobile ? closeMobileSidebar : undefined}
    />
  );

  if (view === 'admin' && isAdmin) {
    return (
      <>
        <AdminPanel onClose={() => setView('chat')} />
        <ToastHost />
        <ConfirmHost />
        <ServerOverlay />
      </>
    );
  }

  return (
    <div className="flex h-full w-full overflow-hidden text-foreground">
      {isMobile ? (
        <MobileDrawer
          open={mobileSidebarOpen}
          onClose={closeMobileSidebar}
          label={t('btn_toggle_sidebar', 'Toggle sidebar')}
        >
          {sidebar}
        </MobileDrawer>
      ) : (
        !sidebarCollapsed && sidebar
      )}

      <main className="flex min-w-0 flex-1 flex-col">
        <ChatHeader
          onToggleSidebar={() => {
            if (isMobile) setMobileSidebarOpen((v) => !v);
            else setSidebarCollapsed((v) => !v);
          }}
          onOpenWorkspacePicker={openPicker}
          onOpenAdmin={() => setView('admin')}
          selectionMode={selectionMode}
          canSelect={canSelect}
          onToggleSelectionMode={toggleSelection}
        />
        <TodoProgressBar />
        <ChatView
          onOpenWorkspacePicker={openPicker}
          selectionMode={selectionMode}
          onExitSelection={exitSelection}
        />
        <Composer />
      </main>

      <ThinkingPanel open={panelOpen} onClose={closePanel} />

      <WorkspacePickerModal
        open={picker.open}
        workspaceId={picker.workspaceId}
        onClose={() => setPicker({ open: false, workspaceId: null })}
      />
      <RenameWorkspaceModal ws={renameWs} onClose={() => setRenameWs(null)} />
      <DeleteWorkspaceModal ws={removeWs} onClose={() => setRemoveWs(null)} />

      <ToastHost />
      <ConfirmHost />
      <ServerOverlay />
    </div>
  );
}
