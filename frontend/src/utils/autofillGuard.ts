// 防密码管理器误触守卫：给普通表单控件打上 Bitwarden / 1Password / LastPass
// 的忽略标记。
//
// Ant Design 的 <Select showSearch> 会在内部渲染 <input type="search"
// role="combobox">，组件外层收到的属性通常透传不到这个内部 input，浏览器插件
// 就会把它误判成登录账号框并弹出自动填充浮层，遮挡下拉选项。本模块只做两件事：
//
// 1. 初始扫描 root 下所有 <input> / <textarea>；
// 2. 用 MutationObserver 监听 childList/subtree，把随后动态渲染出来的控件补上
//    同样的属性。
//
// 刻意不监听 attributes：守卫自己写属性会再次触发变更，监听 attributes 会形成
// 自触发死循环。
//
// 本文件不依赖 React 或任何第三方库，便于 tests/ 下用 node --test 直接运行。

const GUARD_ATTRIBUTES: ReadonlyArray<readonly [string, string]> = [
  ['data-bwignore', 'true'],
  ['data-1p-ignore', 'true'],
  ['data-lpignore', 'true'],
  ['autocomplete', 'off'],
];

// 这些类型的控件本来就是密码框 / 非文本输入，密码管理器不会误判，也不该被覆盖。
const EXEMPT_INPUT_TYPES = new Set([
  'password',
  'hidden',
  'checkbox',
  'radio',
  'file',
  'submit',
  'button',
  'reset',
  'image',
]);

const CANDIDATE_SELECTOR = 'input, textarea';

function isElementNode(node: unknown): node is Element {
  return (
    typeof node === 'object' &&
    node !== null &&
    (node as Node).nodeType === 1 &&
    typeof (node as Element).getAttribute === 'function' &&
    typeof (node as Element).querySelectorAll === 'function'
  );
}

function shouldGuard(element: Element): boolean {
  const tagName = element.tagName?.toLowerCase();
  if (tagName === 'textarea') {
    return true;
  }
  if (tagName !== 'input') {
    return false;
  }
  // 未声明 type 的 input 等同于 text，同样要守卫。
  const type = (element.getAttribute('type') ?? 'text').trim().toLowerCase();
  return !EXEMPT_INPUT_TYPES.has(type);
}

function guardElement(element: Element): void {
  for (const [name, value] of GUARD_ATTRIBUTES) {
    // 只在值不相等时写入：避免重复 setAttribute，也避免无意义的重排。
    if (element.getAttribute(name) !== value) {
      element.setAttribute(name, value);
    }
  }
}

function guardCandidates(candidates: Iterable<Element>): void {
  for (const element of candidates) {
    if (shouldGuard(element)) {
      guardElement(element);
    }
  }
}

function guardIncludingSelf(node: Node): void {
  if (!isElementNode(node)) {
    return;
  }
  if (shouldGuard(node)) {
    guardElement(node);
  }
  guardCandidates(Array.from(node.querySelectorAll(CANDIDATE_SELECTOR)));
}

/**
 * 在 `root`（默认 `document`）上安装防自动填充守卫，返回卸载函数。
 *
 * 卸载函数会断开 MutationObserver；调用方在组件卸载时执行它即可。
 */
export function installAutofillGuard(root: ParentNode = document): () => void {
  guardCandidates(Array.from(root.querySelectorAll(CANDIDATE_SELECTOR)));

  const ObserverCtor = typeof MutationObserver === 'undefined' ? undefined : MutationObserver;
  if (!ObserverCtor) {
    // 非浏览器环境（例如 SSR 或纯 node 单测）没有 MutationObserver：
    // 初始扫描仍然生效，但不注册监听。
    return () => {};
  }

  const observer = new ObserverCtor((records) => {
    for (const record of records) {
      for (const addedNode of Array.from(record.addedNodes)) {
        guardIncludingSelf(addedNode);
      }
    }
  });

  observer.observe(root as Node, { childList: true, subtree: true });

  return () => {
    observer.disconnect();
  };
}
