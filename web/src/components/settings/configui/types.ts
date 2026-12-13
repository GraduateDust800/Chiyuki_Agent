/* ------------------------------------------------------------------ *
 * config_ui — declarative schema for a plugin's custom config page.
 *
 * The schema lives in the plugin's own YAML under a top-level `config_ui:`
 * key (it is presentation only and never reaches the plugin). When it is
 * missing the WebUI falls back to the generic auto-generated form.
 * ------------------------------------------------------------------ */

export type ConfigUiFieldType =
  | 'text'
  | 'textarea'
  | 'password'
  | 'number'
  | 'switch'
  | 'select'
  | 'radio'
  | 'slider'
  | 'tags'
  | 'list'
  | 'json'
  | 'color'
  | 'code'
  | 'static';

export interface ConfigUiOption {
  value: unknown;
  label: string;
  description?: string;
}

export type ConfigUiRawOption =
  | string
  | number
  | boolean
  | null
  | { value?: unknown; label?: string; description?: string };

export interface ConfigUiField {
  /** Dotted path into the config: `headless`, `connection.mode`, `a.b[0].c`. */
  key: string;
  type?: ConfigUiFieldType;
  label?: string;
  help?: string;
  placeholder?: string;
  /** String / number / boolean or `{ value, label }` entries. */
  options?: ConfigUiRawOption[] | Record<string, string>;
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  rows?: number;
  width?: 'full' | 'half' | 'third' | 'auto';
  default?: unknown;
  /** Store `null` instead of `''` when the input is cleared. */
  nullable?: boolean;
  readonly?: boolean;
  monospace?: boolean;
  /** Simple conditions evaluated against the current config, e.g. `mode == "reverse"`. */
  visible_if?: string;
  disabled_if?: string;
  /** Sub-field definitions for `type: list` rows. */
  items?: ConfigUiField[];
  /** Tiny label shown next to the field label. */
  badge?: string;
  /** Show the raw config key on the right hand side of the label. */
  show_key?: boolean;
  /** Text content for `type: static`. */
  text?: string;
}

export interface ConfigUiSection {
  id?: string;
  title?: string;
  icon?: string;
  description?: string;
  collapsed?: boolean;
  /** Overrides the page-level column count for this section. */
  columns?: 1 | 2 | 3;
  fields: ConfigUiField[];
}

export interface ConfigUiTheme {
  accent?: string;
  accent_fg?: string;
  radius?: string;
  font?: string;
  surface?: string;
  border?: string;
  text?: string;
  muted?: string;
  background?: string;
  max_width?: string;
  gap?: string;
}

export interface ConfigUiSchema {
  title?: string;
  subtitle?: string;
  icon?: string;
  /** `sections` stacks cards; `tabs` shows one section at a time. */
  layout?: 'sections' | 'tabs';
  /** Default column count for field grids. */
  columns?: 1 | 2 | 3;
  theme?: ConfigUiTheme;
  /** Inline CSS, scoped to the page (supports `&` as the page root). */
  css?: string;
  /** Extra CSS file resolved by the backend (relative to the config file). */
  css_file?: string;
  /** Render the auto-generated form for keys the schema does not mention. */
  show_extra?: boolean;
  extra_title?: string;
  extra_collapsed?: boolean;
  sections?: ConfigUiSection[];
  fields?: ConfigUiField[];
  /** Backend-reported, recoverable schema problems. */
  _errors?: string[];
}
