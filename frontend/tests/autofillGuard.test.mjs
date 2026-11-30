import assert from 'node:assert/strict';
import { test } from 'node:test';

import { installAutofillGuard } from '../src/utils/autofillGuard.ts';

// node --test 没有 DOM（仓里也没有 jsdom 依赖），这里用一个只覆盖本模块所需能力的
// 最小桩；与浏览器语义对齐的关键点：tagName 大写、属性按字符串比较、
// querySelectorAll('input, textarea') 返回后代元素。
class FakeElement {
  constructor(tagName) {
    this.nodeType = 1;
    this.tagName = tagName.toUpperCase();
    this.attributes = new Map();
    this.children = [];
    this.writes = [];
  }

  appendChild(child) {
    this.children.push(child);
    return child;
  }

  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }

  setAttribute(name, value) {
    this.writes.push([name, String(value)]);
    this.attributes.set(name, String(value));
  }

  querySelectorAll(selector) {
    const wanted = selector.split(',').map((part) => part.trim().toUpperCase());
    const found = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (wanted.includes(child.tagName)) {
          found.push(child);
        }
        walk(child);
      }
    };
    walk(this);
    return found;
  }
}

class FakeDocument extends FakeElement {
  constructor() {
    super('#document');
    this.nodeType = 9;
  }
}

class FakeMutationObserver {
  static instances = [];

  constructor(callback) {
    this.callback = callback;
    this.targets = [];
    this.options = [];
    this.disconnected = 0;
    this.delivered = 0;
    this.dropped = 0;
    FakeMutationObserver.instances.push(this);
  }

  observe(target, options) {
    this.targets.push(target);
    this.options.push(options);
  }

  disconnect() {
    this.disconnected += 1;
  }

  // 只模拟 childList 记录的 addedNodes 部分；attributes 记录本模块刻意不监听。
  // disconnect 之后再产生的记录浏览器不会再投递，桩也保持一致。
  emit(...addedNodes) {
    if (this.disconnected > 0) {
      this.dropped += 1;
      return;
    }
    this.delivered += 1;
    this.callback([{ type: 'childList', addedNodes }], this);
  }

  static last() {
    return FakeMutationObserver.instances[FakeMutationObserver.instances.length - 1];
  }
}

const GUARDED_ATTRIBUTES = {
  'data-bwignore': 'true',
  'data-1p-ignore': 'true',
  'data-lpignore': 'true',
  autocomplete: 'off',
};

const EXEMPT_INPUT_TYPES = [
  'password',
  'hidden',
  'checkbox',
  'radio',
  'file',
  'submit',
  'button',
  'reset',
  'image',
];

function element(tagName, attributes = {}) {
  const node = new FakeElement(tagName);
  for (const [name, value] of Object.entries(attributes)) {
    node.setAttribute(name, value);
  }
  node.writes = [];
  return node;
}

function documentWith(...children) {
  const root = new FakeDocument();
  for (const child of children) {
    root.appendChild(child);
  }
  return root;
}

function installGuarded(root) {
  const previous = globalThis.MutationObserver;
  FakeMutationObserver.instances = [];
  globalThis.MutationObserver = FakeMutationObserver;
  const cleanup = installAutofillGuard(root);
  return {
    cleanup,
    observer: FakeMutationObserver.last(),
    restore() {
      if (previous === undefined) {
        delete globalThis.MutationObserver;
      } else {
        globalThis.MutationObserver = previous;
      }
    },
  };
}

function assertGuarded(node, label = node.tagName) {
  for (const [name, value] of Object.entries(GUARDED_ATTRIBUTES)) {
    assert.equal(node.getAttribute(name), value, `${label} 缺少 ${name}="${value}"`);
  }
}

function assertNotGuarded(node, label = node.tagName) {
  for (const name of Object.keys(GUARDED_ATTRIBUTES)) {
    assert.equal(node.getAttribute(name), null, `${label} 不应被写入 ${name}`);
  }
}

test('初始扫描给文本输入与 textarea 打标记，密码/非文本控件保持豁免', () => {
  const text = element('input');
  const search = element('input', { type: 'search', role: 'combobox' });
  const textarea = element('textarea');
  const exempt = EXEMPT_INPUT_TYPES.map((type) => element('input', { type }));
  const root = documentWith(text, search, textarea, ...exempt);

  const guard = installGuarded(root);
  try {
    assertGuarded(text);
    assertGuarded(search);
    assertGuarded(textarea);
    EXEMPT_INPUT_TYPES.forEach((type, index) => assertNotGuarded(exempt[index], `input[type=${type}]`));
  } finally {
    guard.cleanup();
    guard.restore();
  }
});

test('后插入的节点（含嵌套的 role="combobox" 与 textarea）同样被打上标记', () => {
  const root = documentWith();
  const guard = installGuarded(root);
  try {
    // 真实 <Select showSearch> 是在下拉/搜索框挂载时才渲染内部 input，
    // 首次扫描时它还不存在，只能靠 MutationObserver 补上。
    const wrapper = element('div', { class: 'ant-select-selection-search' });
    const combobox = wrapper.appendChild(element('input', { type: 'search', role: 'combobox' }));
    const textarea = element('textarea');
    assertNotGuarded(combobox);
    assertNotGuarded(textarea);

    guard.observer.emit(wrapper);
    guard.observer.emit(textarea);

    assertGuarded(combobox, 'Select 内部 combobox');
    assertGuarded(textarea);
  } finally {
    guard.cleanup();
    guard.restore();
  }
});

test('动态插入的密码框等豁免类型不会被覆盖', () => {
  const root = documentWith();
  const guard = installGuarded(root);
  try {
    const password = element('input', { type: 'PASSWORD' });
    const hidden = element('input', { type: 'hidden' });
    guard.observer.emit(password, hidden);
    assertNotGuarded(password, 'input[type=PASSWORD]');
    assertNotGuarded(hidden, 'input[type=hidden]');
  } finally {
    guard.cleanup();
    guard.restore();
  }
});

test('属性值已相等时不重复写入，只补缺的部分', () => {
  const node = element('input', { 'data-bwignore': 'true', autocomplete: 'off' });
  const root = documentWith(node);

  const guard = installGuarded(root);
  try {
    assert.deepEqual(node.writes, [
      ['data-1p-ignore', 'true'],
      ['data-lpignore', 'true'],
    ]);
    assertGuarded(node);
  } finally {
    guard.cleanup();
    guard.restore();
  }
});

test('cleanup 断开 observer，之后新节点不再被打标记', () => {
  const root = documentWith();
  const guard = installGuarded(root);
  assert.equal(typeof guard.cleanup, 'function');
  guard.cleanup();
  try {
    assert.equal(guard.observer.disconnected, 1);

    const late = element('input', { type: 'text' });
    guard.observer.emit(late);
    assert.equal(guard.observer.dropped, 1);
    assertNotGuarded(late);
  } finally {
    guard.restore();
  }
});

test('只监听 childList/subtree，绝不监听 attributes（防自触发死循环）', () => {
  const guard = installGuarded(documentWith());
  try {
    assert.equal(guard.observer.options.length, 1);
    assert.deepEqual(guard.observer.options[0], { childList: true, subtree: true });
    assert.equal('attributes' in guard.observer.options[0], false);
  } finally {
    guard.cleanup();
    guard.restore();
  }
});

test('按 AntD <Select showSearch> 内部结构构造的 DOM 节点被补上四个忽略属性', () => {
  const root = documentWith();
  const guard = installGuarded(root);
  try {
    // 这里刻意用手工构造的合成 DOM 验证守卫本身，不渲染 React 组件：
    // app.tsx 的挂载接线由 lint / type-check / build 覆盖。
    // 结构与 AntD 6 <Select showSearch> 实际渲染一致：外层 div 拿不到内部 input。
    const select = element('div', { class: 'ant-select ant-select-show-search' });
    const selector = select.appendChild(element('div', { class: 'ant-select-selector' }));
    const selectionSearch = selector.appendChild(element('span', { class: 'ant-select-selection-search' }));
    const internalInput = selectionSearch.appendChild(
      element('input', {
        class: 'ant-select-selection-search-input',
        type: 'search',
        role: 'combobox',
        'aria-autocomplete': 'list',
      }),
    );

    guard.observer.emit(select);

    assertGuarded(internalInput, '<Select showSearch> 内部 input');
    // 守卫不改动组件自身属性，避免影响搜索过滤、清空按钮等既有交互。
    assert.equal(internalInput.getAttribute('role'), 'combobox');
    assert.equal(internalInput.getAttribute('aria-autocomplete'), 'list');
    assert.equal(internalInput.getAttribute('class'), 'ant-select-selection-search-input');
  } finally {
    guard.cleanup();
    guard.restore();
  }
});

test('没有 MutationObserver 的环境仍完成初始扫描，且 cleanup 可安全调用', () => {
  const previous = globalThis.MutationObserver;
  delete globalThis.MutationObserver;
  try {
    const node = element('input', { type: 'text' });
    const cleanup = installAutofillGuard(documentWith(node));
    assertGuarded(node);
    assert.equal(typeof cleanup, 'function');
    cleanup();
  } finally {
    if (previous !== undefined) {
      globalThis.MutationObserver = previous;
    }
  }
});
