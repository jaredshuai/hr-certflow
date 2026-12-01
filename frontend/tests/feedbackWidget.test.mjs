import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  extractTraceId,
  getLastErrorId,
  getRecentTraces,
  initFeedbackWidgetRuntime,
  installFeedbackContext,
  isFeedbackWidgetEnabled,
  mountFeedbackWidgetScript,
  normalizeTracePath,
  recordResponseTrace,
  resetFeedbackWidgetForTests,
  resolveFeedbackWidgetUrl,
  traceEntryFromResponse,
} from '../src/utils/feedbackWidget.ts';
import {
  initGlitchtip,
  reportErrorToGlitchtip,
  resetGlitchtipForTests,
} from '../src/utils/glitchtip.ts';

// node --test 没有 DOM：只给生产代码里的 `typeof window` 守卫一个全局桩，
// DOM 行为用下文的合成 document 断言（不宣称覆盖真实浏览器解析细节）。
if (typeof globalThis.window === 'undefined') {
  globalThis.window = {};
}

function createFakeDocument() {
  const scripts = [];
  const head = {
    children: scripts,
    appendChild(element) {
      scripts.push(element);
      return element;
    },
  };
  const doc = {
    head,
    body: null,
    documentElement: null,
    createElement(tagName) {
      return {
        tagName: String(tagName).toUpperCase(),
        attrs: {},
        setAttribute(name, value) {
          this.attrs[name] = String(value);
        },
        getAttribute(name) {
          return this.attrs[name] ?? null;
        },
      };
    },
    querySelector(selector) {
      if (selector !== 'script[data-feedback-widget="true"]') return null;
      return (
        scripts.find(
          (element) =>
            element.tagName === 'SCRIPT' && element.attrs['data-feedback-widget'] === 'true',
        ) ?? null
      );
    },
  };
  return doc;
}

function withConfig(config, run) {
  const hadConfig = '__FEEDBACK_CONFIG__' in window;
  const previous = window.__FEEDBACK_CONFIG__;
  if (config === undefined) {
    delete window.__FEEDBACK_CONFIG__;
  } else {
    window.__FEEDBACK_CONFIG__ = config;
  }
  try {
    return run();
  } finally {
    if (hadConfig) {
      window.__FEEDBACK_CONFIG__ = previous;
    } else {
      delete window.__FEEDBACK_CONFIG__;
    }
  }
}

function withGlitchtipConfig(config, run) {
  const hadConfig = '__GLITCHTIP_CONFIG__' in window;
  const previous = window.__GLITCHTIP_CONFIG__;
  window.__GLITCHTIP_CONFIG__ = config;
  try {
    return run();
  } finally {
    if (hadConfig) {
      window.__GLITCHTIP_CONFIG__ = previous;
    } else {
      delete window.__GLITCHTIP_CONFIG__;
    }
  }
}

const enabled = { feedbackWidgetUrl: '/feedback-dev/widget.js', feedbackAppId: 'hr-certflow-dev' };

// ---------- 配置为空：整体关闭、零 DOM 改动 ----------

test('initFeedbackWidgetRuntime is a no-op when the config is missing or blank', () => {
  const configs = [
    undefined,
    {},
    { feedbackWidgetUrl: '' },
    { feedbackWidgetUrl: '   ' },
    { feedbackAppId: 'hr-certflow-dev' },
  ];
  for (const config of configs) {
    resetFeedbackWidgetForTests();
    const doc = createFakeDocument();
    const mounted = withConfig(config, () => initFeedbackWidgetRuntime(doc));
    assert.equal(mounted, false);
    assert.equal(doc.head.children.length, 0);
    assert.equal(window.__FEEDBACK_CONTEXT__, undefined);
    assert.equal(isFeedbackWidgetEnabled(), false);
  }
});

test('recordResponseTrace keeps the ring buffer empty while the widget is disabled', () => {
  resetFeedbackWidgetForTests();
  const recorded = withConfig({}, () =>
    recordResponseTrace({ config: { url: '/api/v1/employees' }, status: 200, headers: {} }),
  );
  assert.equal(recorded, null);
  assert.deepEqual(getRecentTraces(), []);
});

// ---------- 地址安全校验 ----------

test('resolveFeedbackWidgetUrl rejects unsafe or non-absolute values', () => {
  const rejected = [
    '',
    '   ',
    'javascript:alert(1)',
    'JavaScript:alert(1)',
    'data:text/javascript,alert(1)',
    'vbscript:msgbox(1)',
    'blob:https://example.com/abc',
    '//evil.example.com/widget.js',
    '/\\evil.example.com/widget.js',
    '\\\\evil.example.com/widget.js',
    'feedback-dev/widget.js',
    'http://',
    'https://user:pass@evil.example.com/widget.js',
    'https:///widget.js',
    '/widget .js',
    '/widget\n.js',
    42,
    null,
    undefined,
  ];
  for (const value of rejected) {
    assert.equal(resolveFeedbackWidgetUrl(value), null, `should reject ${String(value)}`);
  }
});

test('resolveFeedbackWidgetUrl accepts single-slash relative and http(s) absolute values', () => {
  assert.equal(resolveFeedbackWidgetUrl(' /feedback-dev/widget.js '), '/feedback-dev/widget.js');
  assert.equal(resolveFeedbackWidgetUrl('https://cdn.example.com/widget.js'), 'https://cdn.example.com/widget.js');
  assert.equal(resolveFeedbackWidgetUrl('HTTP://example.com/widget.js'), 'HTTP://example.com/widget.js');
});

// ---------- 挂载行为 ----------

test('mounts a single async/defer script with feedback attributes for a relative path', () => {
  resetFeedbackWidgetForTests();
  const doc = createFakeDocument();
  const mounted = withConfig(enabled, () => initFeedbackWidgetRuntime(doc));

  assert.equal(mounted, true);
  assert.equal(doc.head.children.length, 1);
  const script = doc.head.children[0];
  assert.equal(script.tagName, 'SCRIPT');
  assert.equal(script.src, '/feedback-dev/widget.js');
  assert.equal(script.async, true);
  assert.equal(script.defer, true);
  assert.equal(script.attrs['data-feedback-widget'], 'true');
  assert.equal(script.attrs['data-app'], 'hr-certflow-dev');
});

test('mounts http(s) widget scripts and omits data-app when appId is blank', () => {
  resetFeedbackWidgetForTests();
  const doc = createFakeDocument();
  withConfig(
    { feedbackWidgetUrl: 'https://cdn.example.com/widget.js', feedbackAppId: '   ' },
    () => initFeedbackWidgetRuntime(doc),
  );

  assert.equal(doc.head.children.length, 1);
  assert.equal(doc.head.children[0].src, 'https://cdn.example.com/widget.js');
  assert.equal('data-app' in doc.head.children[0].attrs, false);
});

test('mounting is idempotent across repeated calls and pre-existing scripts', () => {
  resetFeedbackWidgetForTests();
  const doc = createFakeDocument();
  withConfig(enabled, () => {
    initFeedbackWidgetRuntime(doc);
    initFeedbackWidgetRuntime(doc);
    assert.equal(doc.head.children.length, 1);
  });

  // 模拟 HMR 后重复执行入口：已在 DOM 的 script 不会被替换或重复插入。
  withConfig(enabled, () => initFeedbackWidgetRuntime(doc));
  assert.equal(doc.head.children.length, 1);
  assert.equal(mountFeedbackWidgetScript('/other.js', 'x', doc), null);
});

test('a rejected url never inserts a script', () => {
  resetFeedbackWidgetForTests();
  const doc = createFakeDocument();
  for (const url of ['javascript:alert(1)', '//evil.example.com/widget.js', 'data:text/html,x']) {
    const mounted = withConfig({ feedbackWidgetUrl: url }, () => initFeedbackWidgetRuntime(doc));
    assert.equal(mounted, false);
  }
  assert.equal(doc.head.children.length, 0);
});

// ---------- 只读排障上下文 ----------

test('__FEEDBACK_CONTEXT__ exposes appId and is only installed when enabled', () => {
  resetFeedbackWidgetForTests();
  const doc = createFakeDocument();
  withConfig(enabled, () => initFeedbackWidgetRuntime(doc));

  const context = window.__FEEDBACK_CONTEXT__;
  assert.ok(context);
  assert.equal(context.appId, 'hr-certflow-dev');
  assert.equal(Object.isFrozen(context), true);
  assert.equal(getLastErrorId(), null);
  assert.deepEqual(getRecentTraces(), []);

  resetFeedbackWidgetForTests();
  withConfig({}, () => installFeedbackContext());
  assert.equal(window.__FEEDBACK_CONTEXT__, undefined);
});

test('getLastErrorId returns the most recent GlitchTip eventId', async () => {
  resetFeedbackWidgetForTests();
  resetGlitchtipForTests();
  const doc = createFakeDocument();
  withConfig(enabled, () => initFeedbackWidgetRuntime(doc));

  let sequence = 0;
  const sentry = {
    init() {},
    captureException() {
      sequence += 1;
      return `event-${sequence}`;
    },
  };

  withGlitchtipConfig({ dsn: 'https://public@example.com/1' }, () => {
    assert.equal(initGlitchtip(sentry), true);
  });

  assert.equal(window.__FEEDBACK_CONTEXT__.getLastErrorId(), null);
  await reportErrorToGlitchtip(new Error('boom'));
  assert.equal(window.__FEEDBACK_CONTEXT__.getLastErrorId(), 'event-1');
  await reportErrorToGlitchtip(new Error('boom again'));
  assert.equal(window.__FEEDBACK_CONTEXT__.getLastErrorId(), 'event-2');

  resetGlitchtipForTests();
});

test('getRecentTraces keeps the latest five entries, newest first', () => {
  resetFeedbackWidgetForTests();
  const doc = createFakeDocument();
  withConfig(enabled, () => initFeedbackWidgetRuntime(doc));

  withConfig(enabled, () => {
    for (let index = 0; index < 7; index += 1) {
      recordResponseTrace({
        config: { url: `/api/v1/employees?page=${index}` },
        status: 200 + index,
        headers: {},
      });
    }
  });

  const traces = window.__FEEDBACK_CONTEXT__.getRecentTraces();
  assert.equal(traces.length, 5);
  assert.equal(traces[0].status, 206);
  assert.equal(traces[4].status, 202);
  for (const trace of traces) {
    assert.equal(trace.path, '/api/v1/employees');
    assert.equal(trace.traceId, null);
    assert.equal(typeof trace.timestamp, 'number');
  }

  // 返回的是副本：调用方改动不会污染内部环形缓冲。
  traces[0].path = '/tampered';
  assert.equal(window.__FEEDBACK_CONTEXT__.getRecentTraces()[0].path, '/api/v1/employees');
});

test('trace entries carry traceparent / x-trace-id ids and never keep query strings', () => {
  resetFeedbackWidgetForTests();

  const traceparent = '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01';
  assert.equal(extractTraceId({ traceparent }), '4bf92f3577b34da6a3ce929d0e0e4736');
  assert.equal(extractTraceId({ 'X-Trace-Id': 'abc-123' }), 'abc-123');
  assert.equal(extractTraceId({ 'x-trace-id': 'bad id with spaces' }), null);
  assert.equal(extractTraceId({ traceparent: 'garbage' }), null);
  assert.equal(extractTraceId({}), null);
  assert.equal(extractTraceId(undefined), null);

  const entry = traceEntryFromResponse(
    {
      config: { url: 'https://hr.example.com/api/v1/certificates?token=secret#frag' },
      status: 503,
      headers: { traceparent },
    },
    1700000000000,
  );
  assert.deepEqual(entry, {
    path: '/api/v1/certificates',
    status: 503,
    traceId: '4bf92f3577b34da6a3ce929d0e0e4736',
    timestamp: 1700000000000,
  });
  assert.equal(normalizeTracePath('/api/v1/me?token=x#y'), '/api/v1/me');
  assert.equal(normalizeTracePath(''), '');
});
