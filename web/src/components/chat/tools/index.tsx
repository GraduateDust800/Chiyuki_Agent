import type { ReactNode } from 'react';
import { t } from '../../../lib/i18n';
import { attachmentsFromPayload } from '../../../lib/attachments';
import type { ToolCall } from '../../../types';
import {
  artifactPathOf,
  formatDistance,
  formatDuration,
  isRecord,
  numOf,
  recordsOf,
  text,
  type ToolView,
  type ToolViewProps,
} from './shared';
import { WeatherView } from './WeatherView';
import { RouteView } from './RouteView';
import { PlaceView } from './PlaceView';
import { TerminalView } from './TerminalView';
import { FileView } from './FileView';
import { SendFileView } from './SendFileView';
import { RemoteFilesView } from './RemoteFilesView';
import { SearchResultsView, WebPageView } from './WebView';
import { hasImages, ImageView } from './ImageView';
import { MemoryView } from './MemoryView';
import { ToolSearchView } from './ToolSearchView';
import { SkillView } from './SkillView';
import { SubAgentView } from './SubAgentView';
import { ArchiveView } from './ArchiveView';
import { TimeView } from './TimeView';
import { ImageInspectView } from './ImageInspectView';
import { ImageModelsView } from './ImageModelsView';
import { KbReadView } from './KbReadView';
import { HtmlArtifactView } from './HtmlArtifactView';

/* ------------------------------------------------------------------ icons */

function Icon({ children }: { children: ReactNode }): ReactNode {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
      {children}
    </svg>
  );
}

const ICONS = {
  weather: (
    <Icon>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
    </Icon>
  ),
  route: (
    <Icon>
      <circle cx="6" cy="19" r="2.5" />
      <circle cx="18" cy="5" r="2.5" />
      <path d="M8.5 19H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h6" />
    </Icon>
  ),
  place: (
    <Icon>
      <path d="M21 10c0 6-9 12-9 12s-9-6-9-12a9 9 0 0 1 18 0z" />
      <circle cx="12" cy="10" r="3" />
    </Icon>
  ),
  terminal: (
    <Icon>
      <rect x="2.5" y="4" width="19" height="16" rx="2" />
      <polyline points="7 9 10 12 7 15" />
      <line x1="12" y1="15" x2="17" y2="15" />
    </Icon>
  ),
  file: (
    <Icon>
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <polyline points="14 2 14 8 20 8" />
    </Icon>
  ),
  search: (
    <Icon>
      <circle cx="11" cy="11" r="7" />
      <line x1="16.5" y1="16.5" x2="21" y2="21" />
    </Icon>
  ),
  web: (
    <Icon>
      <circle cx="12" cy="12" r="9" />
      <line x1="3" y1="12" x2="21" y2="12" />
      <path d="M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18z" />
    </Icon>
  ),
  image: (
    <Icon>
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <circle cx="8.5" cy="8.5" r="1.5" />
      <polyline points="21 15 16 10 5 21" />
    </Icon>
  ),
  memory: (
    <Icon>
      <path d="M12 3a4 4 0 0 1 4 4v1a3 3 0 0 1 2 5.2A3 3 0 0 1 16 19a4 4 0 0 1-8 0a3 3 0 0 1-2-5.8A3 3 0 0 1 8 8V7a4 4 0 0 1 4-4z" />
    </Icon>
  ),
  toolbox: (
    <Icon>
      <rect x="2.5" y="6.5" width="19" height="13" rx="2" />
      <path d="M8.5 6.5V5a2 2 0 0 1 2-2h3a2 2 0 0 1 2 2v1.5" />
      <path d="M2.5 12.5h19" />
    </Icon>
  ),
  skill: (
    <Icon>
      <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
      <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
    </Icon>
  ),
  artifact: (
    <Icon>
      <rect x="2.5" y="4" width="19" height="16" rx="2" />
      <path d="M2.5 8.5h19" />
      <path d="M9 13.5l-2 2 2 2" />
      <path d="M15 13.5l2 2-2 2" />
    </Icon>
  ),
  robot: (
    <Icon>
      <rect x="4" y="8" width="16" height="12" rx="2" />
      <circle cx="9" cy="14" r="1" />
      <circle cx="15" cy="14" r="1" />
      <path d="M12 8V4" />
    </Icon>
  ),
  clock: (
    <Icon>
      <circle cx="12" cy="12" r="9" />
      <polyline points="12 7 12 12 15 14" />
    </Icon>
  ),
  archive: (
    <Icon>
      <rect x="3" y="4" width="18" height="4" rx="1" />
      <path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8" />
      <line x1="10" y1="12" x2="14" y2="12" />
    </Icon>
  ),
  grid: (
    <Icon>
      <rect x="3" y="3" width="7" height="7" rx="1.5" />
      <rect x="14" y="3" width="7" height="7" rx="1.5" />
      <rect x="3" y="14" width="7" height="7" rx="1.5" />
      <rect x="14" y="14" width="7" height="7" rx="1.5" />
    </Icon>
  ),
};

/* --------------------------------------------------------------- helpers */

function hasArray(data: unknown, key: string): boolean {
  return isRecord(data) && Array.isArray(data[key]) && data[key].length > 0;
}

function recordsIn(data: unknown, key: string): Record<string, unknown>[] {
  return isRecord(data) ? recordsOf(data[key]) : [];
}

/* ------------------------------------------------------------------ views */

const WEATHER_VIEW: ToolView = {
  id: 'weather',
  names: ['amap_weather'],
  icon: ICONS.weather,
  defaultOpen: true,
  title: () => t('tool_view_weather', '天气'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const first = recordsIn(data, 'forecasts')[0];
    if (!first) return text(data.city);
    return [text(data.city), text(first.dayweather), text(first.daytemp) ? `${text(first.daytemp)}°` : '']
      .filter(Boolean)
      .join(' · ');
  },
  matches: ({ data }) => hasArray(data, 'forecasts'),
  render: WeatherView,
};

const ROUTE_VIEW: ToolView = {
  id: 'route',
  names: [
    'amap_direction_walking',
    'amap_direction_driving',
    'amap_bicycling',
    'amap_direction_transit',
    'amap_distance',
  ],
  icon: ICONS.route,
  defaultOpen: true,
  title: ({ tool }) => {
    switch (tool.name) {
      case 'amap_direction_walking':
        return t('tool_view_walking', '步行路线');
      case 'amap_direction_driving':
        return t('tool_view_driving', '驾车路线');
      case 'amap_bicycling':
        return t('tool_view_bicycling', '骑行路线');
      case 'amap_direction_transit':
        return t('tool_view_transit', '公交路线');
      default:
        return t('tool_view_distance', '距离测量');
    }
  },
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const path = recordsIn(data, 'paths')[0];
    if (path) {
      return [formatDistance(numOf(path.distance)), formatDuration(numOf(path.duration))]
        .filter((value) => value !== '—')
        .join(' · ');
    }
    const transit = recordsIn(data, 'transits')[0];
    if (transit) return formatDuration(numOf(transit.duration));
    const distance = recordsIn(data, 'results')[0];
    if (distance) return formatDistance(numOf(distance.distance));
    return '';
  },
  matches: ({ data }) => {
    if (!isRecord(data)) return false;
    if (hasArray(data, 'paths') || hasArray(data, 'transits')) return true;
    const results = recordsIn(data, 'results');
    return results.length > 0 && numOf(results[0].distance) != null;
  },
  render: RouteView,
};

const PLACE_VIEW: ToolView = {
  id: 'place',
  names: [
    'amap_geo',
    'amap_regeocode',
    'amap_ip_location',
    'amap_text_search',
    'amap_around_search',
    'amap_search_detail',
  ],
  icon: ICONS.place,
  defaultOpen: true,
  title: ({ tool }) =>
    tool.name.includes('search') ? t('tool_view_poi', '地点搜索') : t('tool_view_place', '地点'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const pois = recordsIn(data, 'pois');
    if (pois.length) return t('tool_view_poi_count', '{n} 个结果').replace('{n}', String(pois.length));
    if (text(data.name)) return text(data.name);
    if (text(data.formatted_address)) return text(data.formatted_address);
    const geo = recordsIn(data, 'results')[0];
    if (geo) return [text(geo.city), text(geo.district)].filter(Boolean).join(' ');
    return [text(data.city), text(data.province)].filter(Boolean).join(' ');
  },
  matches: ({ data }) => {
    if (!isRecord(data)) return false;
    if (hasArray(data, 'pois')) return true;
    if (text(data.name) || text(data.formatted_address) || text(data.township) || text(data.rectangle)) return true;
    const results = recordsIn(data, 'results');
    return results.length > 0 && (!!text(results[0].location) || !!text(results[0].adcode));
  },
  render: PlaceView,
};

const TERMINAL_VIEW: ToolView = {
  id: 'terminal',
  names: ['execute_shell', 'execute_python_code', 'pip_install'],
  icon: ICONS.terminal,
  defaultOpen: true,
  title: ({ tool }) => {
    if (tool.name === 'execute_python_code') return t('tool_view_python', 'Python 执行');
    if (tool.name === 'pip_install') return t('tool_view_pip', '安装依赖');
    return t('tool_view_shell', '终端');
  },
  summary: ({ tool }) => {
    const args = isRecord(tool.args) ? tool.args : {};
    const command = text(args.command) || text(args.package_name);
    return command ? (command.length > 60 ? `${command.slice(0, 60)}…` : command) : '';
  },
  matches: ({ data }) =>
    isRecord(data) && ('stdout' in data || 'stderr' in data || 'return_code' in data),
  render: TerminalView,
};

const FILE_VIEW: ToolView = {
  id: 'file',
  names: ['read_file', 'write_file', 'edit_file', 'list_files', 'glob', 'grep'],
  icon: ICONS.file,
  defaultOpen: true,
  title: ({ tool }) => {
    const labels: Record<string, string> = {
      read_file: t('tool_view_read_file', '读取文件'),
      write_file: t('tool_view_write_file', '写入文件'),
      edit_file: t('tool_view_edit_file', '编辑文件'),
      list_files: t('tool_view_list_files', '目录列表'),
      glob: t('tool_view_glob', '文件匹配'),
      grep: t('tool_view_grep', '内容搜索'),
    };
    return labels[tool.name] || tool.name;
  },
  summary: ({ tool, data }) => {
    const args = isRecord(tool.args) ? tool.args : {};
    const fullPath = (isRecord(data) ? text(data.path) || text(data.base) : '') || text(args.path);
    if (fullPath) {
      const parts = fullPath.split(/[\\/]/);
      const base = parts[parts.length - 1];
      const parent = parts[parts.length - 2];
      return parent ? `${parent}/${base}` : base;
    }
    return text(args.pattern);
  },
  matches: ({ data, tool }) => {
    if (!isRecord(data)) return false;
    switch (tool.name) {
      case 'read_file':
        return !!text(data.content);
      case 'edit_file':
        return data.success !== false;
      case 'write_file':
        return !!text(data.path);
      case 'list_files':
      case 'glob':
        return Array.isArray(data.files) || Array.isArray(data.directories);
      case 'grep':
        return Array.isArray(data.results);
      default:
        return false;
    }
  },
  render: FileView,
};

const HTML_ARTIFACT_VIEW: ToolView = {
  id: 'html_artifact',
  names: ['write_file', 'execute_shell', 'execute_python_code'],
  icon: ICONS.artifact,
  defaultOpen: true,
  title: () => t('tool_view_html_artifact', 'HTML 产物'),
  summary: ({ tool, data }) => {
    const path = artifactPathOf(tool, data);
    return path ? path.split(/[\\/]/).pop() || path : '';
  },
  matches: ({ tool, data }) => {
    if (!isRecord(data)) return false;
    // ``edit_file`` keeps its diff view: only a fresh write (or a shell that
    // reports where it saved the file) becomes a preview.
    if (tool.name === 'write_file') return /\.html?$/i.test(text(data.path));
    return !!artifactPathOf(tool, data);
  },
  render: HtmlArtifactView,
};

const SEND_FILE_VIEW: ToolView = {
  id: 'send_file',
  names: ['send_file'],
  icon: ICONS.file,
  defaultOpen: false,
  title: () => t('tool_view_send_file', '发送文件'),
  summary: ({ data }) => {
    const files = attachmentsFromPayload(data);
    if (!files.length) return '';
    const first = files[0].name;
    return files.length > 1 ? `${first} +${files.length - 1}` : first;
  },
  matches: ({ data }) => attachmentsFromPayload(data).length > 0,
  render: SendFileView,
};

const REMOTE_FILES_VIEW: ToolView = {
  id: 'remote_files',
  // Wildcard: any tool whose result came back from a remote plugin host.
  names: ['*'],
  icon: ICONS.file,
  defaultOpen: false,
  title: () => t('tool_view_remote_files', '远程文件'),
  summary: ({ data }) => {
    const files = attachmentsFromPayload(data);
    if (!files.length) return '';
    return files.length > 1 ? `${files[0].name} +${files.length - 1}` : files[0].name;
  },
  matches: ({ data }) =>
    isRecord(data) && data.remote_artifacts === true && attachmentsFromPayload(data).length > 0,
  render: RemoteFilesView,
};

const SEARCH_VIEW: ToolView = {
  id: 'search',
  names: ['web_search', 'Exa_Search_web_search_exa'],
  icon: ICONS.search,
  defaultOpen: true,
  title: () => t('tool_view_web_search', '网页搜索'),
  summary: ({ data, tool }) => {
    if (isRecord(data) && text(data.query)) return text(data.query);
    const args = isRecord(tool.args) ? tool.args : {};
    return text(args.query);
  },
  matches: ({ data }) => isRecord(data) && recordsIn(data, 'results').length > 0,
  render: SearchResultsView,
};

const WEBPAGE_VIEW: ToolView = {
  id: 'webpage',
  names: ['fetch_webpage', 'Exa_Search_web_fetch_exa'],
  icon: ICONS.web,
  defaultOpen: false,
  title: () => t('tool_view_webpage', '网页内容'),
  summary: ({ data, tool }) => {
    if (isRecord(data)) {
      if (text(data.title)) return text(data.title);
      if (text(data.url)) return text(data.url);
    }
    const args = isRecord(tool.args) ? tool.args : {};
    return text(args.url);
  },
  matches: ({ data, raw }) => {
    if (isRecord(data)) return !!(text(data.content) || text(data.title) || text(data.url));
    return raw.trim().length > 0;
  },
  render: WebPageView,
};

const IMAGE_VIEW: ToolView = {
  id: 'image',
  names: ['search_web_images', 'generate_image'],
  icon: ICONS.image,
  defaultOpen: true,
  title: ({ tool }) =>
    tool.name === 'generate_image' ? t('tool_view_generate_image', '生成图片') : t('tool_view_images', '图片'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const count = recordsIn(data, 'images').length;
    if (count) return t('image_count', '{n} 张图片').replace('{n}', String(count));
    return text(data.query) || text(data.url);
  },
  matches: ({ data, raw }) => hasImages(data, raw),
  render: ImageView,
};

const MEMORY_VIEW: ToolView = {
  id: 'memory',
  names: [
    'store_memory',
    'add_persistent_memory',
    'search_memories',
    'recall_all_memories',
    'get_memory_stats',
    'list_persistent_memories',
    'remove_persistent_memory',
    'learning_search',
    'learning_stats',
    'kb_search',
    'kb_find',
    'kb_list',
    'kb_stats',
  ],
  icon: ICONS.memory,
  defaultOpen: true,
  title: ({ tool }) => (tool.name.startsWith('kb_') ? t('tool_view_kb', '知识库') : t('tool_view_memory', '记忆')),
  summary: ({ data, tool }) => {
    if (isRecord(data)) {
      const listed = ['memories', 'results', 'files', 'items']
        .map((key) => recordsIn(data, key).length)
        .find((count) => count > 0);
      if (listed) return t('tool_view_item_count', '{n} 项').replace('{n}', String(listed));
      if (text(data.message)) return text(data.message);
    }
    const args = isRecord(tool.args) ? tool.args : {};
    return text(args.query) || text(args.name);
  },
  matches: ({ data, tool }) => {
    if (!isRecord(data)) return false;
    if (tool.name === 'get_memory_stats' || tool.name === 'learning_stats') return true;
    if (['memories', 'results', 'files', 'items', 'atoms', 'entries'].some((key) => hasArray(data, key))) return true;
    return !!text(data.message) || (!!text(data.content) && !!text(data.atom_id));
  },
  render: MemoryView,
};

const TOOL_SEARCH_VIEW: ToolView = {
  id: 'tool_search',
  names: ['load_tools', 'search_tools'],
  icon: ICONS.toolbox,
  defaultOpen: true,
  title: () => t('tool_view_tool_search', '工具检索'),
  summary: ({ raw }) => {
    const loaded = raw.match(/Loaded for the next step:\s*(.+)/);
    if (loaded) return loaded[1].replace(/\.$/, '').trim();
    if (/^No tool matched/m.test(raw.trim())) return t('tool_view_tool_search_none', '没有匹配');
    return '';
  },
  matches: ({ raw }) => raw.trim().length > 0,
  render: ToolSearchView,
};

const SKILL_VIEW: ToolView = {
  id: 'skill',
  names: [
    'load_skill',
    'list_skills',
    'manage_skill',
    'install_skill',
    'uninstall_skill',
    'set_skill_enabled',
  ],
  icon: ICONS.skill,
  defaultOpen: true,
  title: ({ tool }) => {
    switch (tool.name) {
      case 'load_skill':
        return t('tool_view_skill_load', '载入技能');
      case 'list_skills':
        return t('tool_view_skill_list', '技能列表');
      case 'install_skill':
        return t('tool_view_skill_install', '安装技能');
      case 'uninstall_skill':
        return t('tool_view_skill_uninstall', '卸载技能');
      case 'set_skill_enabled':
        return t('tool_view_skill_toggle', '技能开关');
      default:
        return t('tool_view_skill', '技能');
    }
  },
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const listed = ['skills', 'drafts', 'installed']
      .map((key) => recordsIn(data, key).length)
      .find((count) => count > 0);
    if (listed) return t('tool_skill_count', '{n} 个技能').replace('{n}', String(listed));
    return text(data.name) || text(data.id);
  },
  matches: ({ data }) => {
    if (!isRecord(data)) return false;
    return (
      Array.isArray(data.skills) ||
      Array.isArray(data.drafts) ||
      Array.isArray(data.installed) ||
      !!text(data.content) ||
      !!text(data.id)
    );
  },
  render: SkillView,
};

const SUB_AGENT_VIEW: ToolView = {
  id: 'sub_agent',
  names: ['create_sub_agent', 'call_sub_agent'],
  icon: ICONS.robot,
  defaultOpen: true,
  title: ({ tool }) =>
    tool.name === 'call_sub_agent'
      ? t('tool_view_subagent_call', '子智能体应答')
      : t('tool_view_subagent_create', '创建子智能体'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const response = text(data.response);
    if (response) return response.replace(/\s+/g, ' ').slice(0, 60);
    return [text(data.name), text(data.model)].filter(Boolean).join(' · ');
  },
  matches: ({ data }) =>
    isRecord(data) && (!!text(data.agent_id) || !!text(data.response) || !!text(data.name)),
  render: SubAgentView,
};

const ARCHIVE_VIEW: ToolView = {
  id: 'archive',
  names: ['recall_archive', 'search_archive'],
  icon: ICONS.archive,
  defaultOpen: true,
  title: ({ tool }) =>
    tool.name === 'search_archive'
      ? t('tool_view_archive_search', '原话检索')
      : t('tool_view_archive_recall', '原话回想'),
  summary: ({ raw }) => {
    const head = raw.split('\n').find((line) => line.trim().startsWith('[原话档案'));
    return head ? head.replace(/^\[[^\]]+\]/, '').trim() : '';
  },
  matches: ({ raw }) => raw.trim().length > 0,
  render: ArchiveView,
};

const TIME_VIEW: ToolView = {
  id: 'time',
  names: ['get_current_time'],
  icon: ICONS.clock,
  defaultOpen: true,
  title: () => t('tool_view_time', '当前时间'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    return [text(data.current_date), text(data.current_time).split('.')[0]].filter(Boolean).join(' ');
  },
  matches: ({ data }) => isRecord(data) && (!!text(data.current_time) || !!text(data.current_date)),
  render: TimeView,
};

const IMAGE_INSPECT_VIEW: ToolView = {
  id: 'image_inspect',
  names: ['view_image'],
  icon: ICONS.image,
  defaultOpen: true,
  title: () => t('tool_view_view_image', '查看图片'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const name = text(data.name) || text(data.path);
    const size = [text(data.width), text(data.height)].filter(Boolean).join('×');
    return [name, size].filter(Boolean).join(' · ');
  },
  matches: ({ data }) => isRecord(data) && (!!text(data.path) || !!text(data.description)),
  render: ImageInspectView,
};

const IMAGE_MODELS_VIEW: ToolView = {
  id: 'image_models',
  names: ['list_image_models', 'image_models'],
  icon: ICONS.grid,
  defaultOpen: true,
  title: () => t('tool_view_image_models', '图片模型'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const matched = numOf(data.matched) ?? recordsIn(data, 'models').length;
    const total = numOf(data.total);
    return total != null
      ? `${matched}/${total}`
      : t('tool_image_models_matched', '匹配 {n} 个').replace('{n}', String(matched));
  },
  matches: ({ data }) => isRecord(data) && Array.isArray(data.models),
  render: ImageModelsView,
};

const KB_READ_VIEW: ToolView = {
  id: 'kb_read',
  names: ['kb_read'],
  icon: ICONS.file,
  defaultOpen: true,
  title: () => t('tool_view_kb_read', '知识库文件'),
  summary: ({ data }) => {
    if (!isRecord(data)) return '';
    const start = numOf(data.start_line);
    const end = numOf(data.end_line);
    return [text(data.name) || text(data.title), start != null ? `L${start}${end != null ? `–${end}` : ''}` : '']
      .filter(Boolean)
      .join(' · ');
  },
  matches: ({ data }) =>
    isRecord(data) && !!text(data.content) && numOf(data.start_line) != null,
  render: KbReadView,
};

const REGISTRY: ToolView[] = [
  WEATHER_VIEW,
  ROUTE_VIEW,
  PLACE_VIEW,
  // Before the terminal/file views: an HTML result is an artifact first.
  HTML_ARTIFACT_VIEW,
  TERMINAL_VIEW,
  FILE_VIEW,
  SEND_FILE_VIEW,
  SEARCH_VIEW,
  WEBPAGE_VIEW,
  IMAGE_VIEW,
  MEMORY_VIEW,
  TOOL_SEARCH_VIEW,
  SKILL_VIEW,
  SUB_AGENT_VIEW,
  ARCHIVE_VIEW,
  TIME_VIEW,
  IMAGE_INSPECT_VIEW,
  IMAGE_MODELS_VIEW,
  KB_READ_VIEW,
  // Wildcard view last so name-specific renderers win.
  REMOTE_FILES_VIEW,
];

export type { ToolView, ToolViewProps } from './shared';
export type { ToolCall } from '../../../types';

/** All renderers that claim this tool name, in priority order. */
export function candidatesFor(name: string): ToolView[] {
  return REGISTRY.filter((view) => view.names.includes(name) || view.names.includes('*'));
}

/**
 * Name-only lookup, used while a call is still streaming and there is no
 * payload for ``matches`` to judge. Later entries win, so the specific result
 * view beats a generic one that merely also accepts the tool (``write_file``
 * stays "写入文件" even though the HTML artifact view claims it too), and
 * wildcards are ignored because they say nothing about the tool itself.
 */
const BY_NAME = new Map<string, ToolView>();
for (const view of REGISTRY) {
  if (view.names.includes('*')) continue;
  for (const name of view.names) BY_NAME.set(name, view);
}

export function viewByName(name: string): ToolView | undefined {
  return BY_NAME.get(name);
}

/** Best-effort JSON parse of a raw tool output. */
export function parseToolOutput(raw: string | undefined): unknown {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('{') || trimmed.startsWith('[') || trimmed.startsWith('"')) {
    try {
      return JSON.parse(trimmed);
    } catch {
      return null;
    }
  }
  return null;
}
