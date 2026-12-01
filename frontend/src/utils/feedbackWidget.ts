// 公共反馈小组件的运行时挂载与只读排障上下文（Item #137）。
//
// 纪律约束：
// - 配置不进仓库：镜像内 `feedback-config.js` 只是空占位（`window.__FEEDBACK_CONFIG__ = {}`），
//   真实脚本地址与应用标识由部署侧 ConfigMap 以 subPath 覆盖注入；本文件不含任何
//   真实集群地址或业务标识。
// - 配置为空/空白即整体关闭：零 DOM 改动、零网络请求、零内存缓冲。
// - 只挂载经安全校验的地址：仅允许以单个 `/` 开头的相对路径或 http(s) 绝对地址，
//   `javascript:`、`data:`、`//evil.com`、`/\evil.com` 等一律拒绝。
// - 幂等：已存在 `script[data-feedback-widget="true"]` 时不再插入，HMR 或重复调用
//   都不会产生多个 script。
// - 本文件不 import 任何 UI 依赖，便于 tests/ 下用 node --test 直接运行。
import { getLastGlitchtipEventId } from './glitchtip.ts';

/** 运行时注入的反馈小组件配置（由 feedback-config.js 写入 window）。 */
export interface FeedbackRuntimeConfig {
  feedbackWidgetUrl?: string;
  feedbackAppId?: string;
}

/** 单条接口响应排障记录：只保留 non-sensitive 字段。 */
export interface FeedbackTraceEntry {
  /** 接口路径：已剔除 origin、query 与 hash，绝不记录查询参数。 */
  path: string;
  /** HTTP 状态码；拿不到时为 0。 */
  status: number;
  /** 从 traceparent / x-trace-id 响应头提取的链路 ID；无则为 null。 */
  traceId: string | null;
  /** 响应到达时间（epoch ms）。 */
  timestamp: number;
}

/** 暴露给排障者的只读上下文（`window.__FEEDBACK_CONTEXT__`）。 */
export interface FeedbackContext {
  readonly appId: string;
  getLastErrorId(): string | null;
  getRecentTraces(): FeedbackTraceEntry[];
}

declare global {
  interface Window {
    __FEEDBACK_CONFIG__?: FeedbackRuntimeConfig;
    __FEEDBACK_CONTEXT__?: FeedbackContext;
  }
}

const SCRIPT_ATTR = 'data-feedback-widget';
const SCRIPT_SELECTOR = `script[${SCRIPT_ATTR}="true"]`;
const TRACE_LIMIT = 5;
const APP_ID_LIMIT = 128;
// traceparent: version-traceId-spanId-flags，traceId 固定 32 位十六进制。
const TRACEPARENT_PATTERN = /^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$/i;
// x-trace-id 形态不固定，只接受 ASCII 安全子集，避免把任意响应头内容带到排障面板。
const TRACE_ID_PATTERN = /^[A-Za-z0-9._-]{1,128}$/;

function readConfig(): FeedbackRuntimeConfig | undefined {
  if (typeof window === 'undefined') return undefined;
  return window.__FEEDBACK_CONFIG__;
}

/**
 * 校验并规范化反馈小组件脚本地址。
 *
 * 返回可安全插入 `<script src>` 的地址；不合规时返回 null（调用方据此保持关闭）。
 * 规则：单个 `/` 开头的站内相对路径，或 http/https 绝对地址；其余协议、协议相对
 * 地址（`//`）、反斜杠变体（`/\`）与含空白/控制字符的串一律拒绝。
 */
export function resolveFeedbackWidgetUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const url = raw.trim();
  if (!url) return null;
  // 空白与控制字符在浏览器 URL 解析里可能被忽略，会把 `java\nscript:` 变成可执行串。
  if (/[\u0000-\u001f\u007f\s]/.test(url)) return null;
  // 反斜杠在部分 URL 解析实现中等价于 `/`，`/\evil.com` 会变成协议相对地址。
  if (url.includes('\\')) return null;
  if (url.startsWith('//')) return null;

  if (url.startsWith('/')) return url;

  if (/^https?:\/\//i.test(url)) {
    // 先做字面量 authority 校验：`https:///widget.js` 会被 URL 解析成主机名 widget.js，
    // 属于明显的配置错误，直接拒绝而不是“能解析就放行”。
    const authority = url.replace(/^https?:\/\//i, '').split(/[/?#]/, 1)[0] ?? '';
    if (!authority) return null;
    try {
      const parsed = new URL(url);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
      if (!parsed.hostname) return null;
      // 地址里带凭据会让浏览器把账号密码发到第三方，直接视为配置错误。
      if (parsed.username || parsed.password) return null;
      return url;
    } catch {
      return null;
    }
  }

  // javascript: / data: / blob: / 纯相对路径（无前导 `/`）等全部拒绝。
  return null;
}

function normalizeAppId(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  return raw.trim().slice(0, APP_ID_LIMIT);
}

/** 是否已启用（配置了合法脚本地址）。未启用时所有采集均为 no-op。 */
export function isFeedbackWidgetEnabled(): boolean {
  return resolveFeedbackWidgetUrl(readConfig()?.feedbackWidgetUrl) !== null;
}

/**
 * 插入反馈小组件脚本；已存在同标记 script 时保持幂等。
 * 返回新插入的 script 元素；未启用、地址非法或已挂载时返回 null。
 */
export function mountFeedbackWidgetScript(
  url: string,
  appId?: string,
  doc?: Document,
): HTMLScriptElement | null {
  const target = doc ?? (typeof document === 'undefined' ? undefined : document);
  if (!target) return null;

  const existing = target.querySelector(SCRIPT_SELECTOR);
  if (existing) return null;

  const script = target.createElement('script');
  script.async = true;
  script.defer = true;
  script.src = url;
  script.setAttribute(SCRIPT_ATTR, 'true');
  const normalizedAppId = normalizeAppId(appId);
  if (normalizedAppId) {
    script.setAttribute('data-app', normalizedAppId);
  }
  const parent = target.head ?? target.body ?? target.documentElement;
  if (!parent) return null;
  parent.appendChild(script);
  return script;
}

function readHeader(headers: unknown, name: string): string | null {
  if (!headers) return null;
  const target = name.toLowerCase();
  if (typeof (headers as Headers).get === 'function') {
    try {
      const value = (headers as Headers).get(name);
      return typeof value === 'string' && value.trim() ? value.trim() : null;
    } catch {
      return null;
    }
  }
  if (typeof headers !== 'object') return null;
  for (const [key, value] of Object.entries(headers as Record<string, unknown>)) {
    if (key.toLowerCase() !== target) continue;
    if (typeof value === 'string') return value.trim() || null;
    if (Array.isArray(value) && typeof value[0] === 'string') return value[0].trim() || null;
    return null;
  }
  return null;
}

/** 从响应头提取链路 ID；两者都没有或形态不可信时返回 null。 */
export function extractTraceId(headers: unknown): string | null {
  const traceparent = readHeader(headers, 'traceparent');
  if (traceparent) {
    const match = TRACEPARENT_PATTERN.exec(traceparent);
    if (match) return match[1].toLowerCase();
  }
  const xTraceId = readHeader(headers, 'x-trace-id');
  if (xTraceId && TRACE_ID_PATTERN.test(xTraceId)) return xTraceId;
  return null;
}

/** 接口路径归一化：去掉 origin / query / hash，只留 path，避免 query 中的敏感参数入库。 */
export function normalizeTracePath(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  const withoutFragment = trimmed.split('#')[0] ?? '';
  const withoutQuery = withoutFragment.split('?')[0] ?? '';
  if (!withoutQuery) return '';
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(withoutQuery)) {
    try {
      return new URL(withoutQuery).pathname || '/';
    } catch {
      return '';
    }
  }
  return withoutQuery;
}

/**
 * 把 axios 形态的响应转成一条轻量记录（纯函数，便于单测）。
 * 只读取 config.url / status / headers：绝不读取响应体、请求体或请求头。
 */
export function traceEntryFromResponse(response: unknown, now: number): FeedbackTraceEntry | null {
  if (!response || typeof response !== 'object') return null;
  const source = response as {
    config?: { url?: unknown };
    status?: unknown;
    headers?: unknown;
  };
  const path = normalizeTracePath(source.config?.url);
  if (!path) return null;
  const status = typeof source.status === 'number' && Number.isFinite(source.status) ? source.status : 0;
  return { path, status, traceId: extractTraceId(source.headers), timestamp: now };
}

const recentTraces: FeedbackTraceEntry[] = [];

/**
 * 响应拦截器调用入口：仅在反馈小组件启用时记录，未启用时零副作用。
 * 环形缓冲最多保留最近 5 条，最新一条在索引 0。
 */
export function recordResponseTrace(response: unknown): FeedbackTraceEntry | null {
  if (!isFeedbackWidgetEnabled()) return null;
  const entry = traceEntryFromResponse(response, Date.now());
  if (!entry) return null;
  recentTraces.unshift(entry);
  if (recentTraces.length > TRACE_LIMIT) recentTraces.length = TRACE_LIMIT;
  return entry;
}

/** 只读上下文：返回副本，调用方改不坏内部缓冲。 */
export function getRecentTraces(): FeedbackTraceEntry[] {
  return recentTraces.map((entry) => ({ ...entry }));
}

/** 最近一次错误上报（GlitchTip/Sentry）的 eventId；未启用或无错误时为 null。 */
export function getLastErrorId(): string | null {
  return getLastGlitchtipEventId();
}

/**
 * 挂载 `window.__FEEDBACK_CONTEXT__`（仅在启用且地址合规时）。
 * 重复调用覆盖为等价对象，不产生额外 script。
 */
export function installFeedbackContext(): FeedbackContext | null {
  if (typeof window === 'undefined') return null;
  const config = readConfig();
  if (!resolveFeedbackWidgetUrl(config?.feedbackWidgetUrl)) return null;
  const context: FeedbackContext = Object.freeze({
    appId: normalizeAppId(config?.feedbackAppId),
    getLastErrorId,
    getRecentTraces,
  });
  window.__FEEDBACK_CONTEXT__ = context;
  return context;
}

/**
 * 前端入口的一行接线：配置为空时直接返回 false（零 DOM、零请求）；
 * 启用时插入脚本并暴露只读排障上下文。
 */
export function initFeedbackWidgetRuntime(doc?: Document): boolean {
  if (typeof window === 'undefined') return false;
  const config = readConfig();
  const url = resolveFeedbackWidgetUrl(config?.feedbackWidgetUrl);
  if (!url) return false;
  mountFeedbackWidgetScript(url, config?.feedbackAppId, doc);
  installFeedbackContext();
  return true;
}

/** 单测专用：清空环形缓冲与已挂载上下文。生产代码不得调用。 */
export function resetFeedbackWidgetForTests(): void {
  recentTraces.length = 0;
  if (typeof window !== 'undefined') {
    delete window.__FEEDBACK_CONTEXT__;
  }
}
